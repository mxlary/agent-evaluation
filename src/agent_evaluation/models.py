from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

AnswerMode = Literal["semantic", "exact"]
_NAME_SPLIT = re.compile(r"[,，\n]+|->|→")


def parse_names(value: list[str] | str | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = _NAME_SPLIT.split(value)
    else:
        parts = []
        for item in value:
            parts.extend(_NAME_SPLIT.split(str(item)))
    return [part.strip() for part in parts if part.strip()]


class Expected(BaseModel):
    answer: str
    answer_mode: AnswerMode = "semantic"
    tools: list[str] = Field(default_factory=list)
    path: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def split_names(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = dict(value)
        value["tools"] = parse_names(value.get("tools"))
        value["path"] = parse_names(value.get("path"))
        return value


class CaseInput(BaseModel):
    case_id: str
    name: str = ""
    input: str
    expected: Expected


class TestItem(BaseModel):
    case_id: str
    name: str = ""
    input: str


class ValidationItem(BaseModel):
    case_id: str
    expected_answer: str
    expected_tools: list[str] | str = Field(default_factory=list)
    expected_path: list[str] | str = Field(default_factory=list)
    answer_mode: AnswerMode = "semantic"


class AgentProConfig(BaseModel):
    base_url: str
    assistant_id: str
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = 180
    cleanup_threads: bool = True


class JudgeModelConfig(BaseModel):
    base_url: str
    model: str
    api_key: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = 60


class EvaluationOptions(BaseModel):
    concurrency: int = Field(default=2, ge=1, le=8)
    ignore_tools: list[str] = Field(default_factory=lambda: ["write_todos", "task"])
    include_subagent_tools: bool = False


class EvaluationRequest(BaseModel):
    agentpro: AgentProConfig
    judge_model: JudgeModelConfig | None = None
    cases: list[CaseInput] = Field(default_factory=list)
    test_set: list[TestItem] = Field(default_factory=list)
    validation_set: list[ValidationItem] = Field(default_factory=list)
    options: EvaluationOptions = Field(default_factory=EvaluationOptions)
    wait: bool = True

    @model_validator(mode="after")
    def join_dataset(self) -> EvaluationRequest:
        if self.cases and (self.test_set or self.validation_set):
            raise ValueError("传 cases，或传 test_set + validation_set，不要同时传")
        if not self.cases:
            if not self.test_set or not self.validation_set:
                raise ValueError("需要 cases，或同时提供 test_set 和 validation_set")
            validation = {item.case_id: item for item in self.validation_set}
            if len(validation) != len(self.validation_set):
                raise ValueError("validation_set 的 case_id 不能重复")
            test_ids = [item.case_id for item in self.test_set]
            if len(set(test_ids)) != len(test_ids):
                raise ValueError("test_set 的 case_id 不能重复")
            missing = [item.case_id for item in self.test_set if item.case_id not in validation]
            extra = sorted(set(validation) - set(test_ids))
            if missing or extra:
                raise ValueError(f"测试集与验证集 case_id 不一致，缺少 {missing}，多出 {extra}")
            self.cases = [
                CaseInput(
                    case_id=item.case_id,
                    name=item.name,
                    input=item.input,
                    expected=Expected(
                        answer=validation[item.case_id].expected_answer,
                        answer_mode=validation[item.case_id].answer_mode,
                        tools=parse_names(validation[item.case_id].expected_tools),
                        path=parse_names(validation[item.case_id].expected_path),
                    ),
                )
                for item in self.test_set
            ]
        if not self.cases:
            raise ValueError("至少需要一条用例")
        if len(self.cases) > 100:
            raise ValueError("单次最多 100 条用例")
        ids = [case.case_id for case in self.cases]
        if len(set(ids)) != len(ids):
            raise ValueError("case_id 不能重复")
        needs_judge = any(case.expected.answer_mode == "semantic" for case in self.cases)
        if needs_judge and self.judge_model is None:
            raise ValueError("存在 semantic 用例时必须提供 judge_model")
        return self


class ToolCallRecord(BaseModel):
    tool_call_id: str = ""
    tool_name: str
    display_name: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: str = "success"
    scope: str = "main"


class ActualTrace(BaseModel):
    answer: str = ""
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    subagent_tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    thread_id: str = ""
    run_id: str = ""
    runtime_run_id: str = ""


class AlignmentStep(BaseModel):
    expected_index: int | None = None
    actual_index: int | None = None
    tool: str
    status: Literal["match", "missing", "extra"]


class AnswerScore(BaseModel):
    mode: AnswerMode
    score: float | None = None
    rationale: str = ""
    missing_points: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    error: str = ""


class ToolScore(BaseModel):
    score: float | None = None
    expected: list[str] = Field(default_factory=list)
    actual: list[str] = Field(default_factory=list)
    hit: list[str] = Field(default_factory=list)
    missed: list[str] = Field(default_factory=list)
    extra: list[str] = Field(default_factory=list)
    wrong: list[str] = Field(default_factory=list)
    ignored: list[str] = Field(default_factory=list)


class PathScore(BaseModel):
    score: float | None = None
    expected: list[str] = Field(default_factory=list)
    actual: list[str] = Field(default_factory=list)
    alignment: list[AlignmentStep] = Field(default_factory=list)
    mismatch_positions: dict[str, list[int]] = Field(
        default_factory=lambda: {"expected": [], "actual": []}
    )
    order_mismatch: bool = False


class CaseResult(BaseModel):
    case_id: str
    name: str = ""
    status: Literal["succeeded", "failed"]
    error_code: str = ""
    error: str = ""
    input: str = ""
    expected: Expected | None = None
    actual: ActualTrace | None = None
    scores: dict[str, float | None] = Field(default_factory=dict)
    applicability: dict[str, bool] = Field(default_factory=dict)
    weights_applied: dict[str, float] = Field(default_factory=dict)
    total: float | None = None
    answer: AnswerScore | None = None
    tools: ToolScore | None = None
    path: PathScore | None = None
    conclusion: str = ""
    reasons: list[str] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    evaluation_id: str
    status: Literal["succeeded", "partial", "failed"]
    summary: dict[str, Any]
    cases: list[CaseResult]


class AcceptedEvaluation(BaseModel):
    evaluation_id: str
    status: Literal["running"]


class PlatformJudge(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    base_url: str = Field(min_length=1, validation_alias=AliasChoices("base_url", "url", "地址"))
    model: str = Field(min_length=1, validation_alias=AliasChoices("model", "name", "模型"))
    api_key: str = Field(default="", validation_alias=AliasChoices("api_key", "密钥"))


class PlatformRequest(BaseModel):
    """一次评估一题。评估集由平台按用例多次调用。"""

    model_config = ConfigDict(populate_by_name=True)

    assistant_id: str = Field(min_length=1)
    agentpro_base_url: str = Field(
        min_length=1,
        validation_alias=AliasChoices("agentpro_base_url", "agentpro_url", "AgentPro地址"),
    )
    input: str = Field(min_length=1, validation_alias=AliasChoices("input", "user_input", "用户输入"))
    expected_answer: str = Field(min_length=1, validation_alias=AliasChoices("expected_answer", "预期回答内容"))
    expected_tools: list[str] | str | None = Field(
        default=None,
        validation_alias=AliasChoices("expected_tools", "预期工具"),
    )
    expected_path: list[str] | str | None = Field(
        default=None,
        validation_alias=AliasChoices("expected_path", "期望路径"),
    )
    judge_model: PlatformJudge = Field(validation_alias=AliasChoices("judge_model", "裁判模型"))

    @model_validator(mode="before")
    @classmethod
    def lift_flat_judge(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        judge = payload.get("judge_model", payload.get("裁判模型"))
        if isinstance(judge, str):
            payload["judge_model"] = {
                "base_url": payload.get("judge_base_url") or payload.get("裁判模型地址") or "",
                "model": judge,
                "api_key": payload.get("judge_api_key") or payload.get("裁判模型密钥") or "",
            }
        return payload

    @model_validator(mode="after")
    def normalize_names(self) -> PlatformRequest:
        self.agentpro_base_url = self.agentpro_base_url.rstrip("/")
        self.judge_model.base_url = self.judge_model.base_url.rstrip("/")
        self.expected_tools = parse_names(self.expected_tools)
        self.expected_path = parse_names(self.expected_path)
        return self


class PlatformResult(BaseModel):
    actual_answer: str = Field(description="实际最终答复")
    actual_tools: list[str] = Field(description="实际工具，按首次出现去重")
    actual_path: list[str] = Field(description="实际路径，按调用顺序")
    conclusion: str = Field(description="评估结论：完全符合预期、部分符合预期、不符合预期、执行失败")
    answer_score: float | None = Field(description="最终答复得分。执行失败时为 null")
    tool_score: float | None = Field(description="工具选择得分。未填预期工具或执行失败时为 null")
    path_score: float | None = Field(description="路径匹配得分。未填期望路径或执行失败时为 null")
    error: str = ""
