import json

import pytest

from docs.paper.collect_translations import capture
from docs.paper.replay_captured_translations import CapturedCompletions


def test_pacing_and_transport_failure_are_recorded():
    reports = [
        {"id": "machine-1", "system": "schema", "user": "M1 stopped"},
        {"id": "worker-1", "system": "schema", "user": "W1 left"},
    ]
    now = [0.0]
    starts = []

    def sleep(seconds):
        now[0] += seconds

    def send(system, user):
        starts.append(now[0])
        now[0] += 2
        if user == "W1 left":
            raise TimeoutError()
        return {"text": "answer", "input_tokens": 18, "output_tokens": 3,
                "thinking_tokens": 0, "model_version": "example"}

    rows = list(capture(reports, send, rpm=10, clock=lambda: now[0], sleep=sleep))
    assert starts == [0.0, 6.0]
    assert rows[0]["response"]["text"] == "answer"
    assert rows[0]["service_seconds"] == 2
    assert rows[1]["status"] == "error"
    assert rows[1]["error_type"] == "TimeoutError"


def test_daily_or_minute_quota_response_stops_pilot():
    class QuotaError(Exception):
        code = 429

    def send(system, user):
        raise QuotaError()

    report = {"id": "machine-1", "system": "schema", "user": "M1 stopped"}
    rows = list(capture([report, dict(report, id="other")], send, rpm=10))
    assert len(rows) == 1
    assert rows[0]["status"] == "rate_limited"


def test_cached_completion_matches_prompt_and_binds_only_instance_field():
    saved = {
        "status": "ok", "system": "schema",
        "user": "Target instance: paper-case\nReference clock: minute 4\nReport:\nM1 failed",
        "response": {"text": '{"instance_id":"paper-case","narrative_excerpt":"paper-case"}'},
    }
    client = CapturedCompletions((saved,))
    prompt = saved["user"].replace("paper-case", "p5-run-123")
    result = json.loads(client.complete(system="schema", user=prompt))
    assert result == {"instance_id": "p5-run-123", "narrative_excerpt": "paper-case"}
    with pytest.raises(ValueError, match="No saved completion"):
        client.complete(system="schema", user=prompt + "\nRetry")
