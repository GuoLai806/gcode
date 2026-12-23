import json

import httpx
import pytest

from scripts.hard_worker import ask, solve

CASE = dict(id="test", title="echo", statement="Print input", public=[dict(input="a", output="a")],
            hidden="private-sentinel")
pytestmark = pytest.mark.asyncio


def tool(name, path="solution.py"):
    args = dict(file_path=path)
    if name == "WriteFile":
        args["content"] = "print(input())"
    return dict(tool_calls=[dict(id=name, type="function",
                                 function=dict(name=name, arguments=json.dumps(args)))])


def provider(monkeypatch, *messages, cost=10):
    requests = []
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-test-key")

    async def post(self, url, *, headers, json):
        assert url == "https://api.deepseek.com/chat/completions"
        assert json["reasoning_effort"] == "high"
        message = messages[len(requests)]
        requests.append(str(json))
        return httpx.Response(200, json=dict(
            model="deepseek-flash",
            usage=dict(prompt_tokens=6, prompt_cache_hit_tokens=3,
                       completion_tokens=cost - 6, total_tokens=cost),
            choices=[dict(finish_reason="tool_calls" if "tool_calls" in message else "stop",
                          message=message | dict(role="assistant", reasoning_content="secret-sentinel"))],
        ))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return requests


@pytest.mark.parametrize("prior", ["", "print(0)"])
async def test_tool_delivery(monkeypatch, tmp_path, prior):
    steps = [tool("ReadFile")] if prior else []
    sent = provider(monkeypatch, *steps, tool("WriteFile"), dict(content="done"))
    result = await solve(CASE, tmp_path, prior=prior)
    assert result["status"] == "ok", result
    assert result["source"] == (tmp_path / "solution.py").read_text() == "print(input())"
    assert result["tokens"] == result["budget"]["observed_total"] == len(sent) * 10
    assert result["tools"][-1]["tool_name"] == "WriteFile"
    assert "secret-sentinel" not in str(result)
    assert "secret-sentinel" in sent[-1]
    for private in ("private-sentinel", str(tmp_path), "fake-test-key", "Bash"):
        assert private not in str(sent)
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert b"secret-sentinel" not in file.read_bytes()


async def test_denied_and_no_claim(monkeypatch, tmp_path):
    provider(monkeypatch, tool("ReadFile", ".gcode/runtime/tool-calls.sqlite3"),
             tool("WriteFile", "other.py"), dict(content="finished"))
    result = await solve(CASE, tmp_path)
    assert result["status"] == "missing_write"
    assert not (tmp_path / "other.py").exists()
    assert not result["tools"]


async def test_budget(monkeypatch, tmp_path):
    sent = provider(monkeypatch, tool("WriteFile"), cost=64001)
    result = await solve(CASE, tmp_path)
    assert len(sent) == 1 and result["status"] == "budget_exhausted"


async def test_ask(monkeypatch):
    sent = provider(monkeypatch, dict(content='{"ok":1}'), dict(content='[]'))
    result = await ask("give JSON", {})
    assert result["output"] == {"ok": 1} and result["tokens"] == 10
    assert "json_object" in sent[0] and "secret-sentinel" not in str(result)
    assert (await ask("give JSON", {}))["status"] == "invalid_json"


async def test_formal_limits_and_retry_free_timeout(monkeypatch, tmp_path):
    from scripts.hard_worker import FORMAL, PILOT

    sent = provider(monkeypatch, tool("WriteFile"), dict(content="done"), cost=65000)
    post = httpx.AsyncClient.post
    requests = []

    async def capture(self, url, **kwargs):
        requests.append((self.timeout.read, kwargs["json"]))
        if len(requests) > 2:
            raise httpx.ReadTimeout("timeout")
        return await post(self, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", capture)
    result = await solve(CASE, tmp_path, limits=FORMAL)
    assert result["status"] == "ok" and len(sent) == 2
    assert result["budget"]["max_total_tokens"] == 262144
    assert result["budget"]["observed_total"] == 130000
    for profile in (PILOT, FORMAL):
        reply = await ask("unchanged", {"value": 1}, max_tokens=profile.ask_max_tokens,
                          timeout=profile.timeout)
        assert reply["status"] == "ReadTimeout" and len(reply["calls"]) == 1
    assert [(t, r["max_tokens"]) for t, r in requests] == [
        (1800, 65536), (1800, 65536), (600, 8192), (1800, 32768),
    ]
    assert requests[2][1]["messages"] == requests[3][1]["messages"]
    assert all(r["model"] == "deepseek-flash" and r["reasoning_effort"] == "high"
               and r["thinking"] == {"type": "enabled"} for _, r in requests)
