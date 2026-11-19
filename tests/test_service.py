import pytest
from pydantic import ValidationError

from agent_evaluation.agentpro import AgentProError
from agent_evaluation.models import (
    ActualTrace,
    AgentProConfig,
    EvaluationRequest,
    JudgeModelConfig,
    ToolCallRecord,
)
from agent_evaluation.service import evaluate


class FakeRunner:
    def __init__(self, results):
        self.results = results

    async def run(self, case):
        result = self.results[case.case_id]
        if isinstance(result, Exception):
            raise result
        return result


class FakeJudge:
    async def score(self, *, question, expected, actual):
        from agent_evaluation.models import AnswerScore

        if "不用审批" in actual:
            return AnswerScore(mode="semantic", score=0, rationale="结论相反。", contradictions=["不用审批"])
        if actual == "请提交发票。":
            return AnswerScore(mode="semantic", score=50, rationale="遗漏审批记录。", missing_points=["审批记录"])
        return AnswerScore(mode="semantic", score=100, rationale="语义一致。")


def request_body(**overrides):
    body = {
        "agentpro": {"base_url": "http://agentpro.test", "assistant_id": "assistant-1"},
        "judge_model": {"base_url": "http://judge.test/v1", "model": "judge", "api_key": "secret"},
        "cases": [
            {
                "case_id": "path",
                "name": "执行路径错误",
                "input": "机票退改签费用如何核算？",
                "expected": {
                    "answer": "先核查退改签凭证，再核算可报销费用。",
                    "tools": "knowledge_search,cost_calculator",
                    "path": ["knowledge_search", "cost_calculator"],
                },
            },
            {
                "case_id": "failed",
                "name": "执行失败",
                "input": "差旅费超标需要审批吗？",
                "expected": {"answer": "超标差旅费须按制度提交审批。", "tools": ["policy_search"], "path": ["policy_search"]},
            },
        ],
    }
    body.update(overrides)
    return EvaluationRequest.model_validate(body)


@pytest.mark.asyncio
async def test_failed_execution_is_excluded_from_the_average():
    request = request_body()
    runner = FakeRunner(
        {
            "path": ActualTrace(
                answer="应核对改签凭证，再计算可报销金额。",
                tool_calls=[
                    ToolCallRecord(tool_name="cost_calculator"),
                    ToolCallRecord(tool_name="knowledge_search"),
                ],
            ),
            "failed": AgentProError("execution_failed", "模型超时"),
        }
    )
    report = await evaluate(request, runner, FakeJudge())
    assert report.status == "partial"
    assert report.summary["failed"] == 1
    assert report.summary["total"] == 83.5
    failed = next(case for case in report.cases if case.case_id == "failed")
    assert failed.status == "failed"
    assert failed.total is None
    scored = next(case for case in report.cases if case.case_id == "path")
    assert scored.path.order_mismatch is True
    assert scored.tools.score == 100
    assert scored.conclusion == "部分符合预期"


def test_conclusion_bands_follow_the_total_score():
    from agent_evaluation.scoring import conclusion

    assert conclusion(100, 100, 100, 100)[0] == "完全符合预期"
    assert conclusion(90, 100, 90, 100)[0] == "完全符合预期"
    assert conclusion(89.9, 100, 50, 100)[0] == "部分符合预期"
    assert conclusion(60, 60, None, None)[0] == "部分符合预期"
    assert conclusion(59.9, 59.9, None, None)[0] == "不符合预期"
    assert conclusion(34, 100, 0, 0)[0] == "不符合预期"


def test_test_set_and_validation_set_are_joined_by_case_id():
    request = EvaluationRequest.model_validate(
        {
            "agentpro": {"base_url": "http://agentpro.test", "assistant_id": "assistant-1"},
            "test_set": [{"case_id": "c1", "input": "需要什么凭证？"}],
            "validation_set": [
                {
                    "case_id": "c1",
                    "expected_answer": "住宿发票",
                    "expected_tools": "",
                    "expected_path": "",
                    "answer_mode": "exact",
                }
            ],
        }
    )
    assert request.cases[0].expected.answer == "住宿发票"
    assert request.cases[0].expected.tools == []
    assert request.judge_model is None


def test_semantic_cases_require_a_judge_model():
    with pytest.raises(ValidationError):
        EvaluationRequest.model_validate(
            {
                "agentpro": {"base_url": "http://agentpro.test", "assistant_id": "assistant-1"},
                "cases": [{"case_id": "c1", "input": "问题", "expected": {"answer": "答案"}}],
            }
        )
