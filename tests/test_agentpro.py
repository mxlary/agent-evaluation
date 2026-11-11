import httpx
import pytest

from agent_evaluation.agentpro import AgentProClient, extract_trace, iter_sse_text
from agent_evaluation.models import AgentProConfig, CaseInput, Expected

SSE = """\
event: run_started
data: {"type":"run_started","run_id":"eval_1","sequence":1,"data":{"runtime_run_id":"rt_1"}}

event: tool_call
data: {"type":"tool_call","run_id":"eval_1","sequence":2,"data":{"tool_call_id":"c1","tool_name":"knowledge_search","display_name":"知识库检索","arguments":{"query":"住宿"}}}

event: tool_call
data: {"type":"tool_call","run_id":"eval_1","sequence":3,"data":{"tool_call_id":"c2","tool_name":"cost_calculator","scope":{"kind":"subagent"}}}

event: tool_result
data: {"type":"tool_result","run_id":"eval_1","sequence":4,"data":{"tool_call_id":"c1","tool_name":"knowledge_search","result":{"items":[]}}}

event: message_completed
data: {"type":"message_completed","run_id":"eval_1","sequence":5,"data":{"message_id":"m1","content":"请附上住宿发票"}}

event: run_completed
data: {"type":"run_completed","run_id":"eval_1","sequence":6,"data":{}}

"""


def test_extract_trace_keeps_main_tools_and_last_answer():
    trace, terminal, error = extract_trace(iter_sse_text(SSE), thread_id="t1", run_id="eval_1")
    assert terminal == "run_completed"
    assert error == ""
    assert trace.answer == "请附上住宿发票"
    assert [item.tool_name for item in trace.tool_calls] == ["knowledge_search"]
    assert trace.tool_calls[0].status == "success"
    assert [item.tool_name for item in trace.subagent_tool_calls] == ["cost_calculator"]
    assert trace.runtime_run_id == "rt_1"


def test_extract_trace_reports_run_failure():
    events = iter_sse_text(
        'event: run_failed\ndata: {"type":"run_failed","data":{"error_code":"Timeout","message":"模型超时"}}\n\n'
    )
    trace, terminal, error = extract_trace(events)
    assert terminal == "run_failed"
    assert error == "模型超时"
    assert trace.answer == ""


@pytest.mark.asyncio
async def test_client_runs_a_fresh_thread_and_reads_the_semantic_stream():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/threads":
            return httpx.Response(200, json={"thread_id": "t1"})
        if request.method == "POST" and request.url.path == "/threads/t1/runs/stream":
            return httpx.Response(200, text=SSE)
        if request.method == "DELETE" and request.url.path == "/threads/t1":
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"path": request.url.path})

    client = AgentProClient(
        AgentProConfig(base_url="http://agentpro.test", assistant_id="assistant-1", timeout_seconds=5),
        transport=httpx.MockTransport(handler),
    )
    case = CaseInput(
        case_id="c1",
        input="出差住宿费如何报销？",
        expected=Expected(answer="请附上住宿发票", tools=["knowledge_search"]),
    )
    trace = await client.run(case)
    assert trace.thread_id == "t1"
    assert trace.answer == "请附上住宿发票"
    assert [item.tool_name for item in trace.tool_calls] == ["knowledge_search"]
