from agent_evaluation.models import ToolCallRecord
from agent_evaluation.scoring import (
    align,
    applicable_total,
    normalize_exact,
    score_exact,
    score_path,
    score_tools,
)


def call(name: str, display: str = "") -> ToolCallRecord:
    return ToolCallRecord(tool_name=name, display_name=display)


def test_exact_match_ignores_width_space_and_punctuation():
    assert normalize_exact(" 超标费用须审批。 ") == normalize_exact("超标费用须审批")
    assert score_exact("超标费用须审批。", "超标费用须审批").score == 100
    assert score_exact("需要发票", "不需要发票").score == 0
    assert score_exact("需要发票", "").score == 0


def test_tool_recall_does_not_penalize_extra_calls():
    scored = score_tools(["policy_search"], [call("policy_search"), call("general_search")], ignore=["write_todos"])
    assert scored.score == 100
    assert scored.hit == ["policy_search"]
    assert scored.extra == ["general_search"]
    assert scored.wrong == []
    assert scored.missed == []


def test_tool_wrong_is_a_substitute_not_an_extra():
    scored = score_tools(["policy_search"], [call("general_search")], ignore=[])
    assert scored.score == 0
    assert scored.missed == ["policy_search"]
    assert scored.wrong == ["general_search"]
    assert scored.extra == []


def test_tool_display_name_matches_expected_label():
    scored = score_tools(["网页搜索"], [call("web_search", "网页搜索")], ignore=[])
    assert scored.score == 100
    assert scored.hit == ["网页搜索"]


def test_ignored_internal_tools_are_not_scored():
    scored = score_tools(["knowledge_search"], [call("write_todos"), call("knowledge_search")], ignore=["write_todos"])
    assert scored.score == 100
    assert scored.actual == ["knowledge_search"]
    assert scored.ignored == ["write_todos"]


def test_empty_expected_tools_are_not_applicable():
    assert score_tools([], [call("knowledge_search")], ignore=[]).score is None


def test_reversed_path_is_half_and_marked_as_order_mismatch():
    calls = [call("cost_calculator"), call("knowledge_search")]
    scored = score_path(["knowledge_search", "cost_calculator"], calls, ignore=[])
    assert scored.score == 50
    assert scored.order_mismatch is True
    assert scored.mismatch_positions["expected"]
    assert scored.mismatch_positions["actual"]


def test_inserted_step_does_not_lower_path_score():
    calls = [call("knowledge_search"), call("general_search"), call("cost_calculator")]
    scored = score_path(["knowledge_search", "cost_calculator"], calls, ignore=[])
    assert scored.score == 100
    assert scored.mismatch_positions["actual"] == [1]
    assert align(["a", "b"], ["a", "x", "b"])[1].status == "extra"


def test_weights_follow_the_prototype():
    total, weights = applicable_total(100, 100, 50)
    assert weights == {"answer": 0.34, "tool": 0.33, "path": 0.33}
    assert total == 83.5
    two, two_weights = applicable_total(100, 80, None)
    assert two_weights == {"answer": 0.5, "tool": 0.5}
    assert two == 90
    only, only_weights = applicable_total(70, None, None)
    assert only == 70
    assert only_weights == {"answer": 1.0}
