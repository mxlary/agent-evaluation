from __future__ import annotations

import logging
import sys

import uvicorn
from fastapi import FastAPI, HTTPException

from agent_evaluation import __version__
from agent_evaluation.agentpro import AgentProClient, AgentRunner
from agent_evaluation.judge import AnswerJudge, OpenAICompatibleJudge
from agent_evaluation.models import (
    AgentProConfig,
    CaseInput,
    EvaluationOptions,
    EvaluationRequest,
    Expected,
    JudgeModelConfig,
    PlatformRequest,
    PlatformResult,
)
from agent_evaluation.service import evaluate_case, to_platform_result
from agent_evaluation.settings import Settings, SettingsError, get_settings

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Agent Evaluation",
    version=__version__,
    description="单用例评估。平台按用例多次调用，并在请求里提供 AgentPro 地址和裁判模型。",
)


def make_runner(body: PlatformRequest, settings: Settings) -> AgentRunner:
    return AgentProClient(
        AgentProConfig(
            base_url=body.agentpro_base_url,
            assistant_id=body.assistant_id,
            headers=settings.agentpro_headers,
            timeout_seconds=settings.agentpro_timeout_seconds,
            cleanup_threads=settings.agentpro_cleanup_threads,
        )
    )


def make_judge(body: PlatformRequest, settings: Settings) -> AnswerJudge:
    return OpenAICompatibleJudge(
        JudgeModelConfig(
            base_url=body.judge_model.base_url,
            model=body.judge_model.model,
            api_key=body.judge_model.api_key,
            timeout_seconds=settings.judge_timeout_seconds,
        )
    )


def _internal_request(body: PlatformRequest, settings: Settings) -> EvaluationRequest:
    return EvaluationRequest(
        agentpro=AgentProConfig(base_url=body.agentpro_base_url, assistant_id=body.assistant_id),
        judge_model=JudgeModelConfig(
            base_url=body.judge_model.base_url,
            model=body.judge_model.model,
            api_key=body.judge_model.api_key,
        ),
        cases=[
            CaseInput(
                case_id="case",
                input=body.input,
                expected=Expected(
                    answer=body.expected_answer,
                    tools=list(body.expected_tools or []),
                    path=list(body.expected_path or []),
                ),
            )
        ],
        options=EvaluationOptions(concurrency=1, ignore_tools=list(settings.ignore_tools)),
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    try:
        get_settings()
    except (SettingsError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"status": "ready"}


@app.post("/v1/evaluations", response_model=PlatformResult)
async def evaluate_one(body: PlatformRequest) -> PlatformResult:
    try:
        settings = get_settings()
    except (SettingsError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    request = _internal_request(body, settings)
    result = await evaluate_case(request.cases[0], make_runner(body, settings), make_judge(body, settings), request)
    logger.info("assistant %s conclusion %s error_code %s", body.assistant_id, result.conclusion or "执行失败", result.error_code)
    return to_platform_result(result, ignore=settings.ignore_tools)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        settings = get_settings()
    except (SettingsError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    uvicorn.run("agent_evaluation.api:app", host=settings.host, port=settings.port, factory=False)


if __name__ == "__main__":
    main()
