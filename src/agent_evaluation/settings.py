from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Mapping


class SettingsError(RuntimeError):
    def __init__(self, missing: list[str]) -> None:
        self.missing = missing
        super().__init__("缺少环境变量: " + ", ".join(missing))


@dataclass(frozen=True)
class Settings:
    agentpro_timeout_seconds: float = 180
    agentpro_headers: dict[str, str] = field(default_factory=dict)
    agentpro_cleanup_threads: bool = True
    judge_timeout_seconds: float = 60
    ignore_tools: list[str] = field(default_factory=lambda: ["write_todos", "task"])
    host: str = "0.0.0.0"
    port: int = 8090

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        values = os.environ if env is None else env
        return cls(
            agentpro_timeout_seconds=_float(values, "AGENTPRO_TIMEOUT_SECONDS", 180),
            agentpro_headers=_headers(values),
            agentpro_cleanup_threads=_bool(values, "AGENTPRO_CLEANUP_THREADS", True),
            judge_timeout_seconds=_float(values, "JUDGE_TIMEOUT_SECONDS", 60),
            ignore_tools=_names(values.get("AGENT_EVALUATION_IGNORE_TOOLS"), ["write_todos", "task"]),
            host=str(values.get("HOST") or "0.0.0.0"),
            port=int(_float(values, "PORT", 8090)),
        )


def get_settings() -> Settings:
    return Settings.from_env()


def _headers(env: Mapping[str, str]) -> dict[str, str]:
    raw = str(env.get("AGENTPRO_HEADERS") or "").strip()
    headers = json.loads(raw) if raw else {}
    if not isinstance(headers, dict):
        raise RuntimeError("AGENTPRO_HEADERS 必须是 JSON 对象")
    parsed = {str(key): str(value) for key, value in headers.items()}
    authorization = str(env.get("AGENTPRO_AUTHORIZATION") or "").strip()
    if authorization and "Authorization" not in parsed:
        parsed["Authorization"] = authorization if authorization.lower().startswith("bearer ") else f"Bearer {authorization}"
    return parsed


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = str(env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} 不是数字: {raw}") from exc


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = str(env.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "y"}:
        return True
    if raw in {"0", "false", "no", "n"}:
        return False
    raise RuntimeError(f"{name} 必须是 true 或 false")


def _names(raw: str | None, default: list[str]) -> list[str]:
    if raw is None or not str(raw).strip():
        return list(default)
    return [part.strip() for part in str(raw).split(",") if part.strip()]
