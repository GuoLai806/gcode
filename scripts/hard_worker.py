"""Issue #3 live adapter. Only public problems and model-produced solutions."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

import httpx

from gcode.agent import Agent
from gcode.client import OpenAICompatClient
from gcode.permissions.checker import (
    DangerousCommandDetector, Decision, PathSandbox, PermissionChecker, PermissionMode, RuleEngine,
)
from gcode.tools import ToolRegistry
from gcode.tools.base import StreamEnd, TextDelta, ToolCallComplete
from gcode.tools.file_state_cache import FileStateCache
from gcode.tools.read_file import ReadFile
from gcode.tools.write_file import WriteFile

@dataclass(frozen=True)
class Limits:
    solve_max_tokens: int
    solve_budget: int
    ask_max_tokens: int
    timeout: int
    max_turns: int = 4


PILOT = Limits(24576, 64000, 8192, 600)
FORMAL = Limits(65536, 262144, 32768, 1800)
MODEL = "deepseek-flash"
EFFORT = "high"
SYSTEM = (
    "Solve the programming problem in Python 3 using stdin/stdout and the standard library. "
    "Write the complete solution to solution.py with WriteFile. Only solution.py is accessible. "
    "For revision, first use ReadFile on the existing solution.py. No shell or test runner. "
    "You have at most four model turns including the final response. After successful write "
    "give a concise algorithm, complexity and any remaining concerns. Do not claim tests ran."
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


async def request(messages, limit, calls, *, timeout, **options):
    body = dict(model=MODEL, reasoning_effort=EFFORT, thinking={"type": "enabled"},
                messages=messages, max_tokens=limit, **options)
    record = dict(model=MODEL, input_sha256=hashlib.sha256(encode(body).encode()).hexdigest(),
                  max_tokens=limit, tokens=0, status="missing_key")
    calls.append(record)
    start = perf_counter()
    try:
        if not os.getenv("DEEPSEEK_API_KEY"):
            return
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            response = await client.post(
                "https://api.deepseek.com/chat/completions",
                headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]}, json=body,
            )
        record["http"] = response.status_code
        if response.status_code != 200:
            record["status"] = f"http_{response.status_code}"
            return
        data = response.json()
        usage = data["usage"]
        total = usage["prompt_tokens"] + usage["completion_tokens"]
        if total != usage["total_tokens"]:
            raise ValueError("inconsistent usage")
        record.update(model=data["model"], usage=usage, tokens=total)
        choice = data["choices"][0]
        finish = record["finish"] = choice["finish_reason"]
        if finish not in ("stop", "tool_calls"):
            record["status"] = f"finish_{finish}"
            return
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError("invalid message")
        record["status"] = "ok"
        return message
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as exc:
        record["status"] = type(exc).__name__
    finally:
        record["seconds"] = perf_counter() - start


async def ask(system: str, payload: dict, *, max_tokens: int = PILOT.ask_max_tokens,
              timeout: int = PILOT.timeout) -> dict:
    calls = []
    message = await request(
        [{"role": "system", "content": system}, {"role": "user", "content": encode(payload)}],
        max_tokens, calls, timeout=timeout, response_format={"type": "json_object"},
    )
    record = calls[0]
    output = {}
    if message is not None:
        try:
            parsed = json.loads(message["content"])
            if not isinstance(parsed, dict):
                raise ValueError
            output = parsed
        except (KeyError, ValueError, TypeError):
            record["status"] = "invalid_json"
    return dict(status=record["status"], tokens=record["tokens"], seconds=record["seconds"],
                calls=calls, output=output)


class _WorkerClient:
    def __init__(self, task, limits):
        self.limits = limits
        self.calls = []
        # Keep provider reasoning only in memory for tool continuation, never in checkpoints.
        self.messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]

    async def stream(self, conversation, *, system, tools):
        # No host environment, injected instructions or absolute tool paths leave the process.
        for result in conversation.history[-1].tool_results:
            content = "Failed. Use only solution.py; read before overwrite." if result.is_error else (
                "Saved solution.py" if result.content.startswith("Successfully wrote to ") else result.content
            )
            self.messages.append(dict(role="tool", tool_call_id=result.tool_use_id, content=content))
        message = await request(self.messages, self.limits.solve_max_tokens, self.calls,
                                timeout=self.limits.timeout,
                                tools=OpenAICompatClient._convert_tools(tools))
        record = self.calls[-1]
        usage = record.get("usage", {})
        cached = usage.get("prompt_cache_hit_tokens", usage.get("prompt_tokens_details", {}).get("cached_tokens", 0))
        events = []
        if message is not None:
            self.messages.append(message)
            try:
                for tool in message.get("tool_calls") or []:
                    fn = tool["function"]
                    args = json.loads(fn["arguments"])
                    if not isinstance(args, dict):
                        raise ValueError
                    events.append(ToolCallComplete(tool["id"], fn["name"], args))
                if bool(events) != (record["finish"] == "tool_calls"):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                record["status"] = "invalid_tool_call"
            else:
                if message.get("content"):
                    yield TextDelta(message["content"])
                for event in events:
                    yield event
        yield StreamEnd("error" if record["status"] != "ok" else "tool_use" if events else "end_turn",
                        usage.get("prompt_tokens", 0) - cached, usage.get("completion_tokens", 0),
                        cache_read=cached, usage_valid=bool(usage))


class _SolutionOnly(PermissionChecker):
    def __init__(self, work):
        super().__init__(DangerousCommandDetector(), PathSandbox(str(work)), RuleEngine(),
                         mode=PermissionMode.ACCEPT_EDITS)
        self.target = str(work / "solution.py")

    def check(self, tool, arguments):
        if arguments.get("file_path") != self.target:
            return Decision("deny", "Only solution.py is allowed")
        return super().check(tool, arguments)


async def solve(case: dict, work: Path, *, prior: str = "", feedback: str = "",
                limits: Limits = PILOT) -> dict:
    start = perf_counter()
    work = work.resolve()
    work.mkdir(exist_ok=True, parents=True)
    if any(work.iterdir()):
        raise ValueError("Expected empty worker directory")
    target = work / "solution.py"
    if prior:
        target.write_text(prior, encoding="utf-8")
    task = encode({k: case[k] for k in ("id", "title", "statement")} | {
        "public": [{k: item[k] for k in ("input", "output")} for item in case["public"]],
        "revision": bool(prior), "feedback": feedback,
    })
    client = _WorkerClient(task, limits)
    state = FileStateCache()
    tools = ToolRegistry()
    for tool in (ReadFile, WriteFile):
        tools.register(tool(file_state_cache=state))
    agent = Agent(client, tools, "openai-compat", str(work), max_iterations=limits.max_turns,
                  max_total_tokens=limits.solve_budget, permission_checker=_SolutionOnly(work))
    summary = ""
    try:
        summary = await agent.run_to_completion(task)
        status = agent.last_stop_reason
    except Exception as exc:
        status = type(exc).__name__
    finally:
        client.messages.clear()
    source = target.read_text(encoding="utf-8") if target.exists() else ""
    receipts = []
    for row in agent.tool_ledger.list(agent._artifact_scope):
        receipt = {k: row[k] for k in ("call_id", "tool_name", "state")}
        receipt["error"] = json.loads(row["result"])["is_error"] if row["result"] else True
        receipts.append(receipt)
    budget = agent.token_budget.snapshot()
    if client.calls and client.calls[-1]["status"] != "ok":
        status = client.calls[-1]["status"]
    elif status == "completed":
        if not budget["usage_complete"] or budget["overrun"]:
            status = "budget_exhausted"
        elif not source.strip() or not any(
            r["tool_name"] == "WriteFile" and r["state"] == "completed" and not r["error"] for r in receipts
        ):
            status = "missing_write"
        else:
            status = "ok"
    return dict(status=status, source=source, summary=summary, seconds=perf_counter() - start,
                tokens=sum(c["tokens"] for c in client.calls), calls=client.calls, tools=receipts,
                budget=budget)
