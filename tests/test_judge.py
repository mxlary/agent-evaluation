from agent_evaluation.judge import chat_completions_url, judgement_from_payload, parse_judge_payload


def test_chat_url_accepts_host_v1_or_full_path():
    assert chat_completions_url("http://model.test") == "http://model.test/v1/chat/completions"
    assert chat_completions_url("http://model.test/v1/") == "http://model.test/v1/chat/completions"
    assert chat_completions_url("http://model.test/v1/chat/completions") == "http://model.test/v1/chat/completions"


def test_judge_payload_accepts_fenced_json():
    payload = parse_judge_payload('```json\n{"score": 50, "rationale": "遗漏审批", "missing_points": ["审批记录"]}\n```')
    score = judgement_from_payload(payload)
    assert score.score == 50
    assert score.missing_points == ["审批记录"]
