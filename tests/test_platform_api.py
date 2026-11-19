import httpx
import pytest

from agent_evaluation.agentpro import AgentProError
from agent_evaluation.api import app
from agent_evaluation.models import ActualTrace, PlatformRequest, ToolCallRecord
from agent_evaluation.service import to_platform_result
from agent_evaluation.settings import Settings


class ScriptedRunner:
    def __init__(self, result):
        self.result = result

    async def run(self, case):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FixedJudge:
    async def score(self, *, question, expected, actual):
        from agent_evaluation.models import AnswerScore

        return AnswerScore(mode="semantic", score=100, rationale="语义一致。")


def settings() -> Settings:
    return Settings()


def platform_case(**overrides):
    body = {
        "assistant_id": "assistant-1",
        "agentpro_base_url": "http://agentpro.test",
        "input": "机票退改签费用如何核算？",
        "expected_answer": "先核查退改签凭证，再核算可报销费用。",
        "expected_tools": "knowledge_search,cost_calculator",
        "expected_path": ["knowledge_search", "cost_calculator"],
        "judge_model": {
            "base_url": "http://judge.test/v1",
            "model": "judge",
            "api_key": "secret",
        },
    }
    body.update(overrides)
    return body


def test_chinese_request_aliases_are_accepted():
    body = PlatformRequest.model_validate(
        {
            "assistant_id": "assistant-1",
            "AgentPro地址": "http://agentpro.test",
            "用户输入": "出差住宿费如何报销？",
            "预期回答内容": "住宿费报销需提供发票。",
            "预期工具": "knowledge_search",
            "期望路径": "knowledge_search",
            "裁判模型": {"地址": "http://judge.test/v1", "模型": "judge", "密钥": "secret"},
        }
    )
    assert body.agentpro_base_url == "http://agentpro.test"
    assert body.judge_model.model == "judge"
    assert body.input == "出差住宿费如何报销？"
    assert body.expected_tools == ["knowledge_search"]
    assert body.expected_path == ["knowledge_search"]


def test_empty_environment_can_start():
    assert Settings.from_env({}).port == 8090


@pytest.mark.asyncio
async def test_single_case_response_matches_the_platform_contract(monkeypatch):
    monkeypatch.setattr("agent_evaluation.api.get_settings", settings)
    monkeypatch.setattr(
        "agent_evaluation.api.make_runner",
        lambda body, _settings: ScriptedRunner(
            ActualTrace(
                answer="请附上住宿发票，费用按公司差旅额度核销。",
                tool_calls=[
                    ToolCallRecord(tool_name="cost_calculator"),
                    ToolCallRecord(tool_name="knowledge_search"),
                    ToolCallRecord(tool_name="write_todos"),
                ],
            )
        ),
    )
    monkeypatch.setattr("agent_evaluation.api.make_judge", lambda body, _settings: FixedJudge())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://evaluation") as client:
        response = await client.post(
            "/v1/evaluations",
            json=platform_case(),
        )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "actual_answer",
        "actual_tools",
        "actual_path",
        "conclusion",
        "answer_score",
        "tool_score",
        "path_score",
        "error",
    }
    assert body["actual_answer"].startswith("请附上住宿发票")
    assert body["actual_tools"] == ["cost_calculator", "knowledge_search"]
    assert body["actual_path"] == ["cost_calculator", "knowledge_search"]
    assert body["answer_score"] == 100
    assert body["tool_score"] == 100
    assert body["path_score"] == 50
    assert body["conclusion"] == "部分符合预期"
    assert body["error"] == ""
    assert "secret" not in response.text


@pytest.mark.asyncio
async def test_execution_failure_is_not_scored_as_zero(monkeypatch):
    monkeypatch.setattr("agent_evaluation.api.get_settings", settings)
    monkeypatch.setattr(
        "agent_evaluation.api.make_runner",
        lambda body, _settings: ScriptedRunner(AgentProError("execution_timeout", "超过 180 秒未完成")),
    )
    monkeypatch.setattr("agent_evaluation.api.make_judge", lambda body, _settings: FixedJudge())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://evaluation") as client:
        response = await client.post(
            "/v1/evaluations",
            json=platform_case(
                input="差旅费超标需要审批吗？",
                expected_answer="超标差旅费须按制度提交审批。",
                expected_tools=["policy_search"],
                expected_path=["policy_search"],
            ),
        )
    assert response.status_code == 200
    body = response.json()
    assert body["conclusion"] == "执行失败"
    assert body["answer_score"] is None
    assert body["tool_score"] is None
    assert body["path_score"] is None
    assert "180" in body["error"]


def test_blank_expected_tool_and_path_scores_are_null():
    from agent_evaluation.models import AnswerScore, CaseResult, Expected

    result = CaseResult(
        case_id="case",
        status="succeeded",
        input="需要什么凭证？",
        expected=Expected(answer="住宿发票"),
        actual=ActualTrace(answer="提交住宿发票即可。"),
        scores={"answer": 100, "tool": None, "path": None},
        tools=None,
        path=None,
        conclusion="完全符合预期",
        answer=AnswerScore(mode="semantic", score=100),
    )
    viewed = to_platform_result(result)
    assert viewed.tool_score is None
    assert viewed.path_score is None
    assert viewed.conclusion == "完全符合预期"
