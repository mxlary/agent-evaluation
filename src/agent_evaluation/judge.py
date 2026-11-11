from __future__ import annotations

import json
import re
from typing import Any, Protocol

import httpx

from agent_evaluation.models import AnswerScore, JudgeModelConfig
from agent_evaluation.prompts import JUDGE_SYSTEM, judge_user_prompt

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class JudgeError(RuntimeError):
    pass


class AnswerJudge(Protocol):
    async def score(self, *, question: str, expected: str, actual: str) -> AnswerScore: ...


def chat_completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def parse_judge_payload(text: str) -> dict[str, Any]:
    cleaned = _FENCE.sub("", (text or "").strip())
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < start:
        raise JudgeError("裁判模型没有返回 JSON")
    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise JudgeError("裁判模型返回的 JSON 无法解析") from exc
    if not isinstance(payload, dict) or "score" not in payload:
        raise JudgeError("裁判模型返回缺少 score")
    return payload


def judgement_from_payload(payload: dict[str, Any]) -> AnswerScore:
    try:
        score = float(payload["score"])
    except (TypeError, ValueError) as exc:
        raise JudgeError("裁判模型的 score 不是数字") from exc
    if score < 0 or score > 100:
        raise JudgeError("裁判模型的 score 超出 0-100")
    return AnswerScore(
        mode="semantic",
        score=score,
        rationale=str(payload.get("rationale") or ""),
        missing_points=[str(item) for item in payload.get("missing_points") or []],
        contradictions=[str(item) for item in payload.get("contradictions") or []],
    )


class OpenAICompatibleJudge:
    def __init__(self, config: JudgeModelConfig) -> None:
        self.config = config

    async def score(self, *, question: str, expected: str, actual: str) -> AnswerScore:
        if not (actual or "").strip():
            return AnswerScore(mode="semantic", score=0, rationale="未产生回答。")
        headers = dict(self.config.headers)
        if self.config.api_key and "Authorization" not in headers:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        body = {
            "model": self.config.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": JUDGE_SYSTEM},
                {"role": "user", "content": judge_user_prompt(question=question, expected=expected, actual=actual)},
            ],
        }
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=10)
        async with httpx.AsyncClient(timeout=timeout) as client:
            payload = await self._complete(client, headers, body)
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise JudgeError("裁判模型响应缺少 choices[0].message.content") from exc
        if isinstance(content, list):
            content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        return judgement_from_payload(parse_judge_payload(str(content)))

    async def _complete(self, client: httpx.AsyncClient, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        url = chat_completions_url(self.config.base_url)
        structured = {**body, "response_format": {"type": "json_object"}}
        response = await client.post(url, headers=headers, json=structured)
        if response.status_code == 400:
            response = await client.post(url, headers=headers, json=body)
        if response.status_code >= 400:
            raise JudgeError(f"裁判模型 HTTP {response.status_code}")
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise JudgeError("裁判模型响应不是 JSON") from exc
        if not isinstance(payload, dict):
            raise JudgeError("裁判模型响应不是 JSON 对象")
        return payload
