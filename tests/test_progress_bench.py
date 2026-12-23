import json

import httpx

from scripts import progress_bench as bench


def test_replay(tmp_path):
    trials = []
    for arm in "ABC":
        root = tmp_path / arm
        root.mkdir(mode=0o700)
        trials.append(bench.trial(root, arm, False))
    a, b, c = trials
    for run in trials:
        assert run["first"] == a["first"]
        assert run["changes"] == a["changes"]
        assert run["first"]["1"]["messages"] == [run["redelivery"]]
        assert run["first"]["2"]["tools"][-1]["error"]
        assert run["changes"]["2"]["tools"][:3] == run["first"]["2"]["tools"]
        assert run["changes"]["2"]["dispatches"] == ["2.1", "2.2"]
        assert run["first"]["3"]["unknown_write"] and run["first"]["3"]["partial"]
        assert run["first"]["4"]["alive"]
        assert run["duplicate_dispatches"] == 0
        assert run["dispatches"] == ["1.1", "2.1", "2.2", "3.1", "4.1", "5.1", "6.1"]
        assert run["budget"] is None
        assert not any(call.get("error") for call in run["calls"])
        assert run["calls"][-1]["input_sha256"] == a["calls"][-1]["input_sha256"]
        assert run["without_review"]["counts"]["missed"] == 2
        assert run["with_review"]["counts"]["missed"] == 0
        assert run["with_review"]["counts"]["delivered"] == 2
        assert run["with_review"]["counts"]["correct"] == 6
        assert run["without_review"]["counts"]["delivered"] == 2
        assert run["recovery_seconds"] > 0 and run["timeout_wait_seconds"] >= 0.05
    assert a["tables"] == [{}, None]
    assert b["tables"][1] == c["tables"][1]
    assert b["tables"][0]["table"]["2"]["round"] == 1
    assert b["tables"][1]["2"]["round"] == 2
    assert c["tables"][0]["report"]["2"]["ref"] == "2.1/test"
    assert c["calls"][1]["output"]["2"]["ref"] == "2.2/test"
    assert all("report" not in call["role"] for run in [a, b] for call in run["calls"])

    page = a["first"]["1"]
    assert bench.ready(page)
    for override in ({"unknown_write": True}, {"alive": True}, {"head": "other"},
                     {"tools": []}, {"paths": ["private"]}, {"clean": False}):
        assert not bench.ready(page | override)
    for action in ("wait", "escalate", "rework", "accept"):
        decision = {"1": {"action": "accept", "evidence": "ok"}}
        reviewer = {"1": {"action": action, "evidence": "ref"}}
        result = bench.score({"1": page}, a["acceptance"], decision, reviewer, True)
        assert result["tickets"]["1"]["decision"] == action
        assert result["counts"]["delivered"] == int(action == "accept")
    assert not bench.score({"1": page}, a["acceptance"], decision, reviewer, False)["counts"]["delivered"]
    assert not bench.score({"1": page}, a["acceptance"], decision, {}, True)["counts"]["delivered"]


def test_live_adapter_and_bad_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "local-test-only")
    judge = bench.Judge(tmp_path, True)
    item = {"observed": "running", "next": "wait", "ref": "assigned"}
    usage = {"prompt_tokens": 31, "completion_tokens": 7, "prompt_cache_hit_tokens": 9}
    choice = {"finish_reason": "stop", "message": {"content": json.dumps({"1": item})}}
    body = {"model": "returned-version", "usage": usage, "choices": [choice]}

    def respond(url, **kwargs):
        assert url == "https://api.deepseek.com/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer local-test-only"
        request = kwargs["json"]
        assert request["thinking"]["type"] == "enabled"
        assert request["reasoning_effort"] == "high"
        assert request["max_tokens"] == bench.LIMIT
        assert len(request["messages"]) == 2
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", respond)
    table = {"table": {"1": {"last": {"event": "assigned"}}}}
    assert judge.ask("report", table) == {"1": item}
    assert judge.calls[-1]["model"] == "returned-version"
    assert judge.budget.snapshot()["observed_total"] == 38
    choice["finish_reason"] = "length"
    assert judge.ask("report", table) == {}
    choice["finish_reason"] = "stop"
    choice["message"]["content"] = json.dumps({"1": item | {"ref": "not-an-event"}})
    assert judge.ask("report", table) == {}
    assert judge.budget.snapshot()["observed_total"] == 3 * 38
    body.pop("usage")
    assert judge.ask("report", table) == {}
    assert not judge.budget.before_request()
    assert judge.ask("report", table) == {}
    assert judge.calls[-1]["error"] == "budget blocked"
    assert "local-test-only" not in json.dumps(judge.calls)
