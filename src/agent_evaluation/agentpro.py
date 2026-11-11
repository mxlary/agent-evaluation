from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from agent_evaluation.models import ActualTrace, AgentProConfig, CaseInput, ToolCallRecord


class AgentProError(RuntimeError):
    def __init__(self, code: str, message: str, trace: ActualTrace | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.trace = trace


class AgentRunner(Protocol):
    async def run(self, case: CaseInput) -> ActualTrace: ...


@dataclass
class _RunState:
    thread_id: str = ""
    run_id: str = ""
    runtime_run_id: str = ""


def content_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
        return "".join(parts)
    return str(value)


def parse_sse_block(block: str) -> dict[str, Any] | None:
    event_name = ""
    data_lines: list[str] = []
    for line in block.split("\n"):
        if not line or line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if not data_lines and not event_name:
        return None
    raw = "\n".join(data_lines)
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload = {"value": raw}
    if isinstance(payload, dict) and payload.get("type") and "data" in payload:
        return {
            "type": str(payload["type"]),
            "payload": payload.get("data") or {},
            "run_id": payload.get("run_id") or "",
            "sequence": payload.get("sequence"),
        }
    return {"type": event_name or "message", "payload": payload if isinstance(payload, dict) else {}, "run_id": "", "sequence": None}


def iter_sse_text(text: str) -> list[dict[str, Any]]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    events = []
    for block in normalized.split("\n\n"):
        event = parse_sse_block(block)
        if event:
            events.append(event)
    return events


def is_subagent(payload: dict[str, Any]) -> bool:
    if str(payload.get("actor_type") or "") == "subagent":
        return True
    scope = payload.get("scope")
    if not isinstance(scope, dict) or not scope:
        return False
    kind = str(scope.get("kind") or scope.get("actor_type") or "subagent")
    return kind != "main"


def is_blocking_approval(payload: dict[str, Any]) -> bool:
    if payload.get("non_blocking") is True:
        return False
    return str(payload.get("action") or "") != "auto_approved"


def tool_status(payload: dict[str, Any]) -> str:
    result = payload.get("result")
    if isinstance(result, dict):
        status = str(result.get("status") or "").lower()
        if status in {"error", "failed", "fail"}:
            return "error"
    status = str(payload.get("status") or "").lower()
    if status in {"error", "failed", "fail"}:
        return "error"
    return "success"


def extract_trace(events: list[dict[str, Any]], *, thread_id: str = "", run_id: str = "") -> tuple[ActualTrace, str, str]:
    """Return the trace, terminal type, and terminal error message."""
    calls: dict[str, ToolCallRecord] = {}
    order: list[str] = []
    subagent: list[ToolCallRecord] = []
    messages: list[str] = []
    deltas: dict[str, list[str]] = {}
    runtime_run_id = ""
    terminal = ""
    error = ""
    for event in events:
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        kind = str(event.get("type") or "")
        if kind == "run_started":
            runtime_run_id = str(payload.get("runtime_run_id") or runtime_run_id)
        elif kind == "tool_call":
            record = ToolCallRecord(
                tool_call_id=str(payload.get("tool_call_id") or ""),
                tool_name=str(payload.get("tool_name") or ""),
                display_name=str(payload.get("display_name") or ""),
                arguments=payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {},
                status="unknown",
                scope="subagent" if is_subagent(payload) else "main",
            )
            if record.scope == "subagent":
                subagent.append(record)
                continue
            key = record.tool_call_id or f"{record.tool_name}:{len(order)}"
            if key not in calls:
                order.append(key)
            calls[key] = record
        elif kind == "tool_result":
            key = str(payload.get("tool_call_id") or "")
            if key in calls:
                calls[key].status = tool_status(payload)
        elif kind == "message_delta" and not is_subagent(payload):
            message_id = str(payload.get("message_id") or "")
            deltas.setdefault(message_id, []).append(content_text(payload.get("delta")))
        elif kind == "message_completed" and not is_subagent(payload):
            text = content_text(payload.get("content")).strip()
            if text:
                messages.append(text)
        elif kind in {"run_completed", "run_failed", "run_cancelled"}:
            terminal = kind
            if kind != "run_completed":
                error = str(payload.get("message") or payload.get("reason") or kind)
    answer = messages[-1] if messages else ""
    if not answer and deltas:
        answer = "".join(next(reversed(deltas.values()))).strip()
    trace = ActualTrace(
        answer=answer,
        tool_calls=[calls[key] for key in order],
        subagent_tool_calls=subagent,
        thread_id=thread_id,
        run_id=run_id,
        runtime_run_id=runtime_run_id,
    )
    return trace, terminal, error


class AgentProClient:
    def __init__(self, config: AgentProConfig, transport: httpx.BaseTransport | None = None) -> None:
        self.config = config
        self.transport = transport

    def _url(self, path: str) -> str:
        return self.config.base_url.rstrip("/") + path

    def _headers(self) -> dict[str, str]:
        return {"Accept": "text/event-stream", **self.config.headers}

    async def run(self, case: CaseInput) -> ActualTrace:
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=10)
        state = _RunState()
        async with httpx.AsyncClient(timeout=timeout, headers=self._headers(), transport=self.transport) as client:
            try:
                trace, terminal, error = await asyncio.wait_for(
                    self._execute(client, case, state),
                    self.config.timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                await self._cancel(client, state)
                raise AgentProError("execution_timeout", f"超过 {self.config.timeout_seconds:g} 秒未完成") from exc
            except AgentProError:
                await self._cancel(client, state)
                raise
            finally:
                if self.config.cleanup_threads and state.thread_id:
                    await self._delete_thread(client, state.thread_id)
        if terminal == "run_failed":
            raise AgentProError("execution_failed", error or "run_failed", trace)
        if terminal == "run_cancelled":
            raise AgentProError("cancelled", error or "run_cancelled", trace)
        if terminal != "run_completed":
            raise AgentProError("execution_failed", "流在终态事件前结束", trace)
        return trace

    async def _execute(
        self,
        client: httpx.AsyncClient,
        case: CaseInput,
        state: _RunState,
    ) -> tuple[ActualTrace, str, str]:
        thread_id = await self._create_thread(client, case)
        state.thread_id = thread_id
        return await self._stream(client, thread_id, case, state)

    async def _create_thread(self, client: httpx.AsyncClient, case: CaseInput) -> str:
        response = await client.post(
            self._url("/threads"),
            json={"metadata": {"source": "agent-evaluation", "case_id": case.case_id}},
        )
        if response.status_code >= 400:
            raise AgentProError("execution_failed", f"创建 thread 失败：HTTP {response.status_code}")
        payload = response.json()
        thread_id = str(payload.get("thread_id") or payload.get("id") or "")
        if not thread_id:
            raise AgentProError("execution_failed", "创建 thread 的响应缺少 thread_id")
        return thread_id

    async def _stream(
        self,
        client: httpx.AsyncClient,
        thread_id: str,
        case: CaseInput,
        state: _RunState,
    ) -> tuple[ActualTrace, str, str]:
        state.run_id = f"eval_{uuid.uuid4().hex[:16]}"
        body = {
            "assistant_id": self.config.assistant_id,
            "input": {"messages": [{"role": "user", "content": case.input}]},
            "metadata": {
                "client_run_id": state.run_id,
                "source": "agent-evaluation",
                "case_id": case.case_id,
            },
        }
        events: list[dict[str, Any]] = []
        async with client.stream("POST", self._url(f"/threads/{thread_id}/runs/stream"), json=body) as response:
            if response.status_code >= 400:
                raw = (await response.aread())[:500].decode("utf-8", errors="replace")
                raise AgentProError("execution_failed", f"runs/stream HTTP {response.status_code}: {raw}")
            buffer = ""
            blocked: tuple[str, str] | None = None
            done = False
            async for chunk in response.aiter_text():
                buffer += chunk.replace("\r\n", "\n").replace("\r", "\n")
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    event = parse_sse_block(block)
                    if event is None:
                        continue
                    events.append(event)
                    self._note_runtime_id(event, state)
                    blocked = self._blocked(event)
                    if blocked or event["type"] in {"run_completed", "run_failed", "run_cancelled"}:
                        done = True
                        break
                if done:
                    break
            if buffer.strip():
                event = parse_sse_block(buffer)
                if event:
                    events.append(event)
                    self._note_runtime_id(event, state)
                    blocked = blocked or self._blocked(event)
        trace, terminal, error = extract_trace(events, thread_id=thread_id, run_id=state.run_id)
        if blocked:
            raise AgentProError(blocked[0], blocked[1], trace)
        return trace, terminal, error

    def _note_runtime_id(self, event: dict[str, Any], state: _RunState) -> None:
        if event.get("type") != "run_started":
            return
        payload = event.get("payload") or {}
        if isinstance(payload, dict) and payload.get("runtime_run_id"):
            state.runtime_run_id = str(payload["runtime_run_id"])

    def _blocked(self, event: dict[str, Any]) -> tuple[str, str] | None:
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            return None
        if event.get("type") == "clarification_required":
            return "blocked_clarification", "run 等待用户补全信息，评估无法继续"
        if event.get("type") == "approval_required" and is_blocking_approval(payload):
            return "blocked_approval", "run 进入人工审批，评估无法继续"
        return None

    async def _cancel(self, client: httpx.AsyncClient, state: _RunState) -> None:
        if not state.thread_id or not (state.runtime_run_id or state.run_id):
            return
        run_id = state.runtime_run_id or state.run_id
        try:
            await client.post(self._url(f"/threads/{state.thread_id}/runs/{run_id}/cancel"), json={})
        except httpx.HTTPError:
            return

    async def _delete_thread(self, client: httpx.AsyncClient, thread_id: str) -> None:
        try:
            await client.delete(self._url(f"/threads/{thread_id}"))
        except httpx.HTTPError:
            return
