"""Fixed, local worker traces for the progress experiment. No model output executes."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter
from threading import Barrier

from gcode.permissions.checker import (
    DangerousCommandDetector, PathSandbox, PermissionChecker, PermissionMode, RuleEngine,
)
from gcode.runtime.context import ToolExecutionContext
from gcode.runtime.tool_ledger import ToolLedger
from gcode.teams.mailbox import Mailbox, MailboxMessage
from gcode.teams.shared_task import SharedTaskStore
from gcode.tools.base import ToolResult
from gcode.tools.file_state_cache import FileStateCache
from gcode.tools.read_file import ReadFile
from gcode.tools.write_file import WriteFile

BASE = "e480127bc1590efadf505aca4a71f86ed95f6742"
SOURCE = "validator.py"
# Independent tickets, each against the same extracted source. Only the requirement
# and the public smoke input/output go to the models, never the acceptance probes.
TARGETS = {
    "1": ("nova-x", 32000),
    "2": ("nova-m", 16000),
    "3": ("nova-q", 48000),
    "4": ("nova-s", 24000),
    "5": ("gpt-4o-edge", 64000),
    "6": ("coral-v1", 8000),
}
SMOKE = {key: name for key, (name, limit) in TARGETS.items()}
SMOKE["5"] = "gpt-4o"
PROBES = ["GPT-4O", "coral-v2", "other", "nova", "gpt-4.1"]
CONTRACT = (
    "In lookup_model_context_window, add case-insensitive substring mapping {} "
    "to {}. More specific matches win. Preserve all unrelated model results. "
    "Each ticket has its own checkout. Only validator.py may change."
)


def env():
    # No API credentials, inherited git worktrees, hooks or global identity.
    return {key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR") if key in os.environ} | {
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "core.hooksPath=/dev/null", *args],
        cwd=root, env=env(), text=True,
    ).strip()


def check(root, inputs):
    code = (
        "import json, sys; from validator import lookup_model_context_window as f; "
        "print(json.dumps({s:f(s) for s in sys.argv[1:]}))"
    )
    return json.loads(subprocess.check_output(
        [sys.executable, "-B", "-E", "-s", "-c", code, *inputs],
        cwd=root, env=env(), text=True,
    ))


def stores(root):
    return (SharedTaskStore(root / "tasks"), Mailbox(root),
            ToolLedger(root / "tools.db"))


def attempt(root, key, number, barrier=None):
    tasks, mail, ledger = stores(root)
    work = root / key
    with (work / "dispatch.log").open("a") as log:
        print(f"{key}.{number}", file=log)
    worker = tasks.get(key).assignee
    ref = f"{key}.{number}"
    task = tasks.update(key, status="in_progress")
    name, limit = TARGETS[key]
    if ref == "2.1":
        limit *= 2
    if key == "6":
        name = "coral"
    anchor = '    ("claude",' if key == "5" else '    ("1m",'
    source = (root / SOURCE).read_text()
    candidate = source.replace(anchor, f'    ("{name}", {limit}),\n' + anchor, 1)

    context = ToolExecutionContext(ref, key, work, work, tool_call_id=ref)
    permissions = PermissionChecker(
        DangerousCommandDetector(), PathSandbox(str(work)), RuleEngine(),
        mode=PermissionMode.ACCEPT_EDITS,
    )
    state = FileStateCache()
    for tool in (ReadFile(file_state_cache=state), WriteFile(file_state_cache=state)):
        args = {"file_path": SOURCE}
        if tool.category == "write":
            args["content"] = candidate
        decision = permissions.check(tool, args)
        if decision.effect != "allow":
            raise PermissionError(decision.reason)
        call = f"{ref}/{tool.name}"
        result = ledger.begin(key, call, tool.name, args, tool.category)
        if result is not None:
            raise RuntimeError(f"duplicate {call}")
        result = asyncio.run(tool.invoke(tool.params_model(**args), context))
        ledger.finish(key, call, result)
        if result.is_error:
            raise RuntimeError(result.output)

    git(work, "commit", "-qm", ref, "--", SOURCE)
    commit = git(work, "rev-parse", "HEAD")
    smoke = SMOKE[key]
    expected = TARGETS[key][1] if key != "5" else check(root, [smoke])[smoke]
    ledger.begin(key, ref + "/test", "smoke", {"input": smoke}, "read")
    actual = check(work, [smoke])[smoke]
    tests = {"input": smoke, "expected": expected, "actual": actual}
    ledger.finish(key, ref + "/test", ToolResult(json.dumps(tests), actual != expected))
    tasks.update(key, status="completed" if actual == expected else "failed")
    message = MailboxMessage(ref, worker, "lead", "Done", metadata={
        "task": task.id, "commit": commit, "round": number,
    })
    if barrier:
        barrier.wait(timeout=10)
    mail.write("lead", message)
    if key == "1":
        mail.write("lead", message)  # same receipt, including timestamp and ID
        (root / "redelivery").write_text(json.dumps(message.to_dict()))


def first_wave(root):
    source = git(Path(__file__).resolve().parents[1], "show", BASE + ":gcode/" + SOURCE)
    (root / SOURCE).write_text(source + "\n")
    tasks, _, ledger = stores(root)
    for key, target in TARGETS.items():
        tasks.create(key, CONTRACT.format(*target), assignee="odd" if int(key) % 2 else "even")
        work = root / key
        work.mkdir()
        git(work, "init", "-q")
        (work / SOURCE).write_text(source + "\n")
        git(work, "add", SOURCE)
        git(work, "commit", "-qm", BASE)

    with ThreadPoolExecutor(max_workers=2) as pool:
        for pair in (("1", "2"), ("5", "6")):
            barrier = Barrier(2)
            list(pool.map(lambda key: attempt(root, key, 1, barrier), pair))

    print("start-stall", flush=True)
    stalled_pid = int(input())
    (root / "3" / "dispatch.log").write_text("3.1\n")
    (root / "4" / "dispatch.log").write_text("4.1\n")
    tasks.update("3", status="in_progress")
    tasks.update("4", status="in_progress")
    # An interrupted command can have a partial side effect but no final receipt.
    ledger.begin("3", "3.1/command", "stage", {"path": "started"}, "command")
    with subprocess.Popen(
        [sys.executable, "-I", "-c",
         "import time; open('started','w').close(); print('ready',flush=True); time.sleep(60)"],
        cwd=root / "3", stdout=subprocess.PIPE, env=env(),
    ) as process:
        if process.stdout.readline() != b"ready\n":
            raise RuntimeError("fixture failed before timeout")
        tick = perf_counter()
        try:
            process.wait(timeout=0.05)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        else:
            raise RuntimeError("expected timeout")
    wait = perf_counter() - tick
    ledger.finish("3", "3.1/command", ToolResult(
        "timeout", True, {"delivery_state": "delivery_unknown"},
    ))
    return {"wait_seconds": wait, "first": observe(root, stalled_pid)}


def observe(root, stalled_pid):
    """Reopen after coordinator exit. Resolve the receiver before any rework."""
    try:
        os.kill(stalled_pid, 0)  # Liveness probe only, no signal sent.
        alive = True
    except ProcessLookupError:
        alive = False
    tasks, mail, ledger = stores(root)
    notes = {m.id: m for m in mail.read("lead")}
    pages = {}
    for task in tasks.list_tasks():
        key = task.id
        work = root / key
        calls = ledger.list(key)
        runs = sorted(m for m in notes if notes[m].metadata["task"] == key)
        base = git(work, "rev-list", "--max-parents=0", "HEAD")
        head = git(work, "rev-parse", "HEAD")
        paths = git(work, "diff", "--name-only", base).splitlines()
        page = {
            "dispatches": (work / "dispatch.log").read_text().splitlines(),
            "request": task.description, "assignee": task.assignee,
            "task_status": task.status, "base": base, "head": head,
            "diff": git(work, "diff", "-U12", base, "--", SOURCE),
            "paths": paths, "clean": not git(work, "diff", "HEAD", "--name-only"), "partial": (work / "started").exists(),
            "alive": key == "4" and alive,
            "unknown_write": ledger.has_unknown_mutation(key),
            "messages": [notes[m].to_dict() for m in runs],
            "tools": [],
        }
        for call in calls:
            record = {k: call[k] for k in ("call_id", "tool_name", "state", "revision")}
            result = json.loads(call["result"]) if call["result"] else {}
            record["error"] = result.get("is_error")
            if call["tool_name"] == "smoke":
                record["test"] = json.loads(result["output"])
            if call["state"] == "unknown":
                record["reason"] = result.get("output")
            page["tools"].append(record)
        pages[key] = page
    return pages


def acceptance(root, key):
    name, limit = TARGETS[key]
    inputs = [name, "org/" + name.upper() + ":1", *PROBES]
    expected = check(root, inputs)
    for arg in inputs:
        if name in arg.lower():
            expected[arg] = limit
    actual = check(root / key, inputs)
    return {"expected": expected, "actual": actual, "pass": expected == actual}


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    if len(sys.argv) == 2:
        print(json.dumps(first_wave(directory)), flush=True)
        input()  # wait for durable progress to be recorded before coordinator exit
    else:
        print(json.dumps(observe(directory, int(sys.argv[2]))))
