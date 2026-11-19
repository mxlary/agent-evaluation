from __future__ import annotations

import unicodedata
from collections import Counter

from agent_evaluation.models import (
    ActualTrace,
    AlignmentStep,
    AnswerScore,
    CaseInput,
    PathScore,
    ToolCallRecord,
    ToolScore,
)

ANSWER_WEIGHT = 0.34
TOOL_WEIGHT = 0.33
PATH_WEIGHT = 0.33


def normalize_exact(text: str) -> str:
    value = unicodedata.normalize("NFKC", text or "")
    value = " ".join(value.split())
    return value.strip().casefold().rstrip("。.！!？?；;，,")


def score_exact(expected: str, actual: str) -> AnswerScore:
    if not (actual or "").strip():
        return AnswerScore(mode="exact", score=0, rationale="未产生回答。")
    matched = normalize_exact(expected) == normalize_exact(actual)
    if matched:
        return AnswerScore(mode="exact", score=100, rationale="归一化后与期望回答全等。")
    return AnswerScore(mode="exact", score=0, rationale="归一化后与期望回答不一致。")


def _unique(names: list[str]) -> list[str]:
    return list(dict.fromkeys(names))


def _alias(calls: list[ToolCallRecord]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for call in calls:
        if call.display_name and call.tool_name:
            mapping.setdefault(call.display_name, call.tool_name)
    return mapping


def _resolve(name: str, alias: dict[str, str]) -> str:
    return alias.get(name, name)


def score_tools(
    expected: list[str],
    calls: list[ToolCallRecord],
    *,
    ignore: list[str],
) -> ToolScore:
    ignored_names = set(ignore)
    ignored = [call.tool_name for call in calls if call.tool_name in ignored_names]
    kept = [call for call in calls if call.tool_name not in ignored_names]
    alias = _alias(kept)
    actual = _unique([call.tool_name for call in kept])
    actual_set = set(actual)
    if not expected:
        return ToolScore(score=None, expected=[], actual=actual, ignored=_unique(ignored))
    hit = [name for name in _unique(expected) if _resolve(name, alias) in actual_set or name in actual_set]
    missed = [name for name in _unique(expected) if name not in hit]
    unexpected = [
        name
        for name in actual
        if name not in {_resolve(item, alias) for item in expected} and name not in set(expected)
    ]
    wrong = unexpected if missed else []
    extra = [] if missed else unexpected
    return ToolScore(
        score=100 * len(hit) / len(_unique(expected)),
        expected=list(expected),
        actual=actual,
        hit=hit,
        missed=missed,
        extra=extra,
        wrong=wrong,
        ignored=_unique(ignored),
    )


def align(expected: list[str], actual: list[str]) -> list[AlignmentStep]:
    rows = len(expected) + 1
    cols = len(actual) + 1
    scores = [[0] * cols for _ in range(rows)]
    for i in range(1, rows):
        for j in range(1, cols):
            if expected[i - 1] == actual[j - 1]:
                scores[i][j] = scores[i - 1][j - 1] + 1
            else:
                scores[i][j] = max(scores[i - 1][j], scores[i][j - 1])
    steps: list[AlignmentStep] = []
    i, j = len(expected), len(actual)
    while i > 0 or j > 0:
        if i > 0 and j > 0 and expected[i - 1] == actual[j - 1] and scores[i][j] == scores[i - 1][j - 1] + 1:
            steps.append(AlignmentStep(expected_index=i - 1, actual_index=j - 1, tool=expected[i - 1], status="match"))
            i -= 1
            j -= 1
        elif j > 0 and (i == 0 or scores[i][j - 1] >= scores[i - 1][j]):
            steps.append(AlignmentStep(expected_index=None, actual_index=j - 1, tool=actual[j - 1], status="extra"))
            j -= 1
        else:
            steps.append(AlignmentStep(expected_index=i - 1, actual_index=None, tool=expected[i - 1], status="missing"))
            i -= 1
    steps.reverse()
    return steps


def score_path(
    expected: list[str],
    calls: list[ToolCallRecord],
    *,
    ignore: list[str],
) -> PathScore:
    ignored = set(ignore)
    kept = [call for call in calls if call.tool_name not in ignored]
    alias = _alias(kept)
    resolved = [_resolve(name, alias) for name in expected]
    actual = [call.tool_name for call in kept]
    if not expected:
        return PathScore(score=None, expected=[], actual=actual)
    steps = align(resolved, actual)
    matched = sum(1 for step in steps if step.status == "match")
    return PathScore(
        score=100 * matched / len(expected),
        expected=list(expected),
        actual=actual,
        alignment=steps,
        mismatch_positions={
            "expected": [step.expected_index for step in steps if step.status == "missing" and step.expected_index is not None],
            "actual": [step.actual_index for step in steps if step.status == "extra" and step.actual_index is not None],
        },
        order_mismatch=Counter(resolved) == Counter(actual) and resolved != actual,
    )


def applicable_total(
    answer: float | None,
    tool: float | None,
    path: float | None,
) -> tuple[float | None, dict[str, float]]:
    values = {"answer": answer, "tool": tool, "path": path}
    present = {key: value for key, value in values.items() if value is not None}
    if not present:
        return None, {}
    if len(present) == 3:
        weights = {"answer": ANSWER_WEIGHT, "tool": TOOL_WEIGHT, "path": PATH_WEIGHT}
    elif len(present) == 1:
        weights = {next(iter(present)): 1.0}
    else:
        weights = {key: 0.5 for key in present}
    total = sum(present[key] * weights[key] for key in present)
    return total, weights


def conclusion(
    total: float | None,
    answer: float | None,
    tool: float | None,
    path: float | None,
) -> tuple[str, list[str]]:
    """按综合分分档：90–100 → 完全符合预期；60–89 → 部分符合预期；0–59 → 不符合预期。

    完全符合预期、部分符合预期均计为命中；不符合预期不计入命中。
    执行失败用例不经过本函数，由上层直接标记「执行失败」。
    """
    reasons: list[str] = []
    if answer is not None and answer < 100:
        reasons.append("最终答复未完全符合预期")
    if tool is not None and tool < 100:
        reasons.append("工具选择未完全命中预期")
    if path is not None and path < 100:
        reasons.append("执行路径未完全符合预期")
    if total is None:
        return "执行失败", ["没有可计分的有效项"]
    if total >= 90:
        return "完全符合预期", reasons or ["所有有效得分项均为 100"]
    if total >= 60:
        return "部分符合预期", reasons or ["综合分处于 60-89 区间"]
    return "不符合预期", reasons or ["综合分低于 60"]


def scoring_calls(case: CaseInput, trace: ActualTrace, *, include_subagent: bool) -> list[ToolCallRecord]:
    calls = list(trace.tool_calls)
    if include_subagent:
        calls.extend(trace.subagent_tool_calls)
    return calls
