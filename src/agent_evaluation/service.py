from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from agent_evaluation.agentpro import AgentProError, AgentRunner
from agent_evaluation.judge import AnswerJudge, JudgeError
from agent_evaluation.models import (
    ActualTrace,
    AnswerScore,
    CaseInput,
    CaseResult,
    EvaluationReport,
    EvaluationRequest,
    PlatformResult,
)
from agent_evaluation.scoring import (
    applicable_total,
    conclusion,
    score_exact,
    score_path,
    score_tools,
    scoring_calls,
)

logger = logging.getLogger(__name__)

FORMULAS = {
    "answer": "semantic：裁判模型判断语义一致性，0-100。exact：归一化后全等为 100，否则为 0。",
    "tool": "命中的期望工具数 / 期望工具数 × 100。多调不降分，漏调降分。",
    "path": "LCS(期望序列, 实际序列) / 期望步数 × 100。",
    "total_three": "回答 × 34% + 工具 × 33% + 路径 × 33%。",
    "total_two": "只剩两项有效指标时，各按 50% 计分，不把 34/33 重新归一。",
    "total_one": "只剩一项有效指标时，该项即综合分。",
    "task_total": "执行成功且评分成功的用例综合分平均值。失败用例不按 0 分计入。",
    "conclusion": "综合分 90-100 → 完全符合预期；60-89 → 部分符合预期；0-59 → 不符合预期。完全符合预期、部分符合预期均计为命中；不符合预期不计入命中。",
}


async def evaluate(
    request: EvaluationRequest,
    runner: AgentRunner,
    judge: AnswerJudge | None,
    *,
    evaluation_id: str = "",
) -> EvaluationReport:
    evaluation_id = evaluation_id or f"eval_{uuid.uuid4().hex[:16]}"
    semaphore = asyncio.Semaphore(request.options.concurrency)

    async def one(case: CaseInput) -> CaseResult:
        async with semaphore:
            return await evaluate_case(case, runner, judge, request)

    cases = await asyncio.gather(*(one(case) for case in request.cases))
    return EvaluationReport(
        evaluation_id=evaluation_id,
        status=_report_status(cases),
        summary=_summary(cases),
        cases=list(cases),
    )


async def evaluate_case(
    case: CaseInput,
    runner: AgentRunner,
    judge: AnswerJudge | None,
    request: EvaluationRequest,
) -> CaseResult:
    try:
        trace = await runner.run(case)
    except AgentProError as exc:
        logger.info("case %s execution failed: %s", case.case_id, exc.code)
        return _failed(case, exc.code, str(exc), exc.trace)
    except Exception as exc:
        logger.exception("case %s execution crashed", case.case_id)
        return _failed(case, "execution_failed", str(exc), None)
    try:
        answer = await _answer(case, trace, judge)
    except JudgeError as exc:
        return _failed(case, "scoring_failed", str(exc), trace)
    except Exception as exc:
        logger.exception("case %s scoring crashed", case.case_id)
        return _failed(case, "scoring_failed", str(exc), trace)
    calls = scoring_calls(case, trace, include_subagent=request.options.include_subagent_tools)
    tools = score_tools(case.expected.tools, calls, ignore=request.options.ignore_tools)
    path = score_path(case.expected.path, calls, ignore=request.options.ignore_tools)
    total, weights = applicable_total(answer.score, tools.score, path.score)
    label, reasons = conclusion(total, answer.score, tools.score, path.score)
    return CaseResult(
        case_id=case.case_id,
        name=case.name,
        status="succeeded",
        input=case.input,
        expected=case.expected,
        actual=trace,
        scores={"answer": answer.score, "tool": tools.score, "path": path.score},
        applicability={"answer": True, "tool": tools.score is not None, "path": path.score is not None},
        weights_applied=weights,
        total=total,
        answer=answer,
        tools=tools,
        path=path,
        conclusion=label,
        reasons=reasons,
    )


async def _answer(case: CaseInput, trace: ActualTrace, judge: AnswerJudge | None) -> AnswerScore:
    if case.expected.answer_mode == "exact":
        return score_exact(case.expected.answer, trace.answer)
    if judge is None:
        raise JudgeError("semantic 用例缺少裁判模型")
    return await judge.score(question=case.input, expected=case.expected.answer, actual=trace.answer)


def _failed(case: CaseInput, code: str, message: str, trace: ActualTrace | None) -> CaseResult:
    return CaseResult(
        case_id=case.case_id,
        name=case.name,
        status="failed",
        error_code=code,
        error=message,
        input=case.input,
        expected=case.expected,
        actual=trace,
        scores={"answer": None, "tool": None, "path": None},
        applicability={"answer": False, "tool": False, "path": False},
    )


def to_platform_result(result: CaseResult, *, ignore: list[str] | None = None) -> PlatformResult:
    ignored = set(ignore or ["write_todos", "task"])
    if result.status != "succeeded":
        names = []
        if result.actual is not None:
            names = [call.tool_name for call in result.actual.tool_calls if call.tool_name not in ignored]
        return PlatformResult(
            actual_answer=result.actual.answer if result.actual else "",
            actual_tools=list(dict.fromkeys(names)),
            actual_path=names,
            conclusion="执行失败",
            answer_score=None,
            tool_score=None,
            path_score=None,
            error=result.error or "执行失败",
        )
    return PlatformResult(
        actual_answer=result.actual.answer if result.actual else "",
        actual_tools=list(result.tools.actual if result.tools else []),
        actual_path=list(result.path.actual if result.path else []),
        conclusion=result.conclusion,
        answer_score=result.scores.get("answer"),
        tool_score=result.scores.get("tool"),
        path_score=result.scores.get("path"),
        error="",
    )


def _report_status(cases: list[CaseResult]) -> str:
    succeeded = sum(case.status == "succeeded" for case in cases)
    if succeeded == len(cases):
        return "succeeded"
    if succeeded == 0:
        return "failed"
    return "partial"


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _summary(cases: list[CaseResult]) -> dict[str, Any]:
    succeeded = [case for case in cases if case.status == "succeeded" and case.total is not None]
    scores: dict[str, float | None] = {}
    for key in ("answer", "tool", "path"):
        values = [case.scores[key] for case in succeeded if case.scores.get(key) is not None]
        scores[key] = _mean([value for value in values if isinstance(value, (int, float))])
    return {
        "case_count": len(cases),
        "succeeded": sum(case.status == "succeeded" for case in cases),
        "failed": sum(case.status == "failed" for case in cases),
        "scores": scores,
        "total": _mean([case.total for case in succeeded if case.total is not None]),
        "weights": {"answer": 34, "tool": 33, "path": 33},
        "formulas": FORMULAS,
    }
