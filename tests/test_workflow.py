from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from gcode.runtime.artifacts import ArtifactStore
from gcode.runtime.store import ConflictError
from gcode.workflow.store import WorkflowStore


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


class MockModel:
    def __init__(self):
        self.variant = "success"
        self.calls = []
        self.toolcalls = 0
        self.worker_count = 0
        self.arrived = threading.Event()

    def reply(self, request):
        messages = request["messages"]
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        self.calls.append(user)
        last_tool = next((m["tool_calls"][0]["function"]["name"] for m in reversed(messages)
                          if m.get("tool_calls")), None)
        if messages[-1]["role"] == "tool" and last_tool == "WriteFile":
            return "Entire workflow is complete. I ran the tests.", None
        if user.startswith("Review the following"):
            return {"interpretation": "Change the requested modules.", "questions": [],
                    "acceptance_ids": self.ac()}, None
        if user.startswith("Plan independent"):
            return {"approach": "Independent files", "test_plan": "Use the approved suite",
                    "tickets": [
                        {"id": letter, "task": f"Fix {letter}", "files": [f"{letter}.py"],
                         "depends_on": [], "acceptance_ids": [ac]}
                        for letter, ac in zip(("a", "b"), self.ac())
                    ]}, None
        if user.startswith("Implement your"):
            if self.variant == "worker_log":
                assert "WorkerLog" not in str(request.get("tools"))
            data = json.loads(user.split("\n", 1)[1])
            letter = data["ticket"]["id"]
            if last_tool != "ReadFile":
                self.worker_count += 1
                self.toolcalls += 1
                return None, ("ReadFile", {"file_path": f"{letter}.py"})
            self.arrived.set()
            if self.variant in {"crash", "pause"}:
                time.sleep(2)
            wrong = self.variant == "always_bad" or (self.variant == "rework" and self.worker_count == 1)
            denied = self.variant == "scope" or (self.variant == "partial" and letter == "b")
            target = "../unsafe.py" if denied else f"{letter}.py"
            self.toolcalls += 1
            return None, ("WriteFile", {"file_path": target, "content": f"value = {0 if wrong else 2}\n"})
        if user.startswith("Independently review"):
            data = json.loads(user.split("\n")[1])
            if self.variant == "worker_log":
                if last_tool != "WorkerLog":
                    self.toolcalls += 1
                    return None, ("WorkerLog", {"ticket": "a"})
                self.review_log = json.loads(messages[-1]["content"])
            if self.variant == "invalid":
                return "PASS", None
            if self.variant == "reviewer_write":
                self.toolcalls += 1
                return None, ("WriteFile", {"file_path": "a.py", "content": "value = 3\n"})
            return {
                **{key: data[key] for key in ("workflow_id", "revision", "reviewer_id", "commit")},
                "verdict": "pass",
                "findings": ([{"id": "f1", "severity": "major", "file": "a.py", "line": 1,
                               "description": "blocking issue despite pass verdict",
                               "acceptance_ids": ["AC-001"], "evidence": [data["commit"]]}]
                             if self.variant == "inconsistent" else []),
                "acceptance_results": [
                    {"id": ac, "status": "pass",
                     "evidence_ids": [t["id"] for t in data["tests"] if ac in t["acceptance_ids"]]}
                    for ac in self.ac()
                ],
            }, None
        return "Ordinary completion", None

    def ac(self):
        return ["AC-001", "AC-002"] if self.variant in {"team", "partial"} else ["AC-001"]


@pytest.fixture
def harness(tmp_path):
    model = MockModel()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body, tool = model.reply(request)
            if tool is None:
                content = body if isinstance(body, str) else json.dumps(body)
                delta, finish = {"content": content}, "stop"
            else:
                name, arguments = tool
                delta = {"tool_calls": [
                    {"id": f"call-{model.toolcalls}", "index": 0, "type": "function",
                     "function": {"name": name, "arguments": json.dumps(arguments)}}
                ]}
                finish = "tool_calls"
            base = {"id": "mock", "created": 1, "object": "chat.completion.chunk", "model": "mock-model"}
            payload = [
                dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": finish}]),
                dict(base, choices=[], usage={"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}),
            ]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for chunk in payload:
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
            except BrokenPipeError:
                pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    repo.mkdir()
    home.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Workflow fixture")
    git(repo, "config", "user.email", "fixture@example.test")
    (repo / ".gitignore").write_text(".gcode/\n")
    (repo / "a.py").write_text("value = 1\n")
    (repo / "b.py").write_text("value = 1\n")
    (repo / "checks").mkdir()
    (repo / "checks/test_a.py").write_text(
        "import unittest\nfrom a import value\n"
        "class Acceptance(unittest.TestCase):\n"
        "    def test_value(self): self.assertEqual(value, 2)\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "baseline")
    config = tmp_path / "provider.yaml"
    config.write_text(yaml.safe_dump({"providers": [
        {"name": "mock", "model": "mock-model", "protocol": "openai-compat",
         "api_key": "fixture-not-a-secret", "base_url": f"http://127.0.0.1:{http.server_port}/v1"}
    ]}))
    env = {**os.environ, "HOME": str(home), "OPENAI_API_KEY": ""}
    specpath = tmp_path / "spec.yaml"

    def spec(merge="local-only", **options):
        if model.variant in {"team", "partial"}:
            (repo / "checks/test_b.py").write_text((repo / "checks/test_a.py").read_text().replace("from a", "from b"))
            git(repo, "add", "checks/test_b.py")
            git(repo, "commit", "-qm", "add B acceptance")
        if model.variant == "mixed_skip":
            test = repo / "checks/test_a.py"
            test.write_text(test.read_text() + "    @unittest.skip('not verified')\n    def test_required(self): pass\n")
            git(repo, "add", "checks/test_a.py")
            git(repo, "commit", "-qm", "test collection includes a skipped assertion")
        specpath.write_text(yaml.safe_dump({
            "request": "Make each module expose value 2.", "scope": "approved files only",
            "acceptance": [{"id": ac, "description": f"value for {ac} is 2"} for ac in model.ac()],
            "writable_files": ["a.py", "b.py"] if len(model.ac()) == 2 else ["a.py"],
            "tests": [{"id": "suite", "path": "checks", "acceptance_ids": model.ac()}],
            "merge_policy": merge, **options,
        }))
        return specpath

    def call(*args, background=False, use_config=True):
        defaults = ["--config", str(config)] if use_config else []
        cmd = [sys.executable, "-m", "gcode", "workflow", *args, *defaults]
        if background:
            return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=repo, env=env, text=True)
        result = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True, timeout=45)
        assert result.stdout, result.stderr
        return result.returncode, json.loads(result.stdout)

    try:
        yield model, repo, spec, call
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize("max_workers", [1, 3])
def test_cli_real_loop_commits_tests_and_independent_review(harness, max_workers):
    model, repo, spec, call = harness
    model.variant = "team" if max_workers == 3 else "success"
    rc, row = call("start", "--mode", "dontAsk", "--spec", str(spec(max_workers=max_workers)))
    assert (rc, row["stage"]) == (0, "COMPLETED"), row
    assert len(row["workers"]) == (2 if max_workers == 3 else 1)
    assert row["delivery"]["commit"] == row["final_review"]["commit"]
    assert row["final_tests"][0]["exit_code"] == 0
    assert row["final_review"]["acceptance_results"][0]["evidence_ids"] == [row["final_tests"][0]["id"]]
    assert row["final_review"]["reviewer_id"] not in {r["actor"] for r in row["workers"].values()}
    assert (repo / "a.py").read_text() == "value = 1\n"
    assert "value = 2" in git(repo, "show", f"{row['delivery']['commit']}:a.py")
    _, status = call("status", row["id"], "--events", use_config=False)
    stages = list(dict.fromkeys(e["target"] for e in status["events"]))
    assert stages == ["REQUIREMENTS", "PLAN", "IMPLEMENT", "TEST", "REVIEW",
                      "INTEGRATE", "DELIVERY_GATE", "COMPLETED"]
    if max_workers == 3:
        reasons = [e["reason"] for e in status["events"]]
        assert max(reasons.index(f"worker {name} started") for name in ("a", "b")) < reasons.index(
            "worker receipt committed"
        )


@pytest.mark.parametrize(("variant", "reason"), [
    ("always_bad", "maximum rework"),
    ("invalid", "schema"),
    ("scope", "permission denied"),
    ("inconsistent", "maximum rework"),
    ("mixed_skip", "maximum rework"),
    ("reviewer_write", "permission denied"),
])
def test_early_final_and_bad_evidence_are_not_success(harness, variant, reason):
    model, _, spec, call = harness
    model.variant = variant
    rc, row = call("start", "--mode", "dontAsk", "--spec", str(spec(max_rework_rounds=0, max_schema_retries=1)))
    assert (rc, row["stage"]) == (3, "BLOCKED"), row
    assert reason in row["reason"]
    assert "delivery" not in row


def test_rework_retains_failed_receipts_and_retests(harness):
    model, _, spec, call = harness
    model.variant = "rework"
    rc, row = call("start", "--mode", "dontAsk", "--spec", str(spec()))
    assert (rc, row["stage"], row["round"]) == (0, "COMPLETED", 1), row
    _, listing = call("worker-log", row["id"], use_config=False)
    first, last = listing["attempts"]
    assert first["attempt"] != last["attempt"]
    _, old = call("worker-log", row["id"], "a", "--attempt", first["attempt"], use_config=False)
    assert old["status"] == "historical" and old["actor"] == first["actor"]
    assert row["feedback"]["evidence"][0]["exit_code"] == 1
    assert row["feedback"]["evidence"][0]["commit"] != row["final_tests"][0]["commit"]


@pytest.mark.parametrize("tamper", ["dirty", "missing_evidence", "none"])
def test_manual_approval_rechecks_current_commit_and_evidence(harness, tamper):
    _, repo, spec, call = harness
    rc, row = call("start", "--mode", "dontAsk", "--spec", str(spec(merge="manual")))
    assert (rc, row["stage"]) == (3, "AWAITING_APPROVAL"), row
    if tamper == "dirty":
        from pathlib import Path
        (Path(row["delivery"]["workspace"]) / "a.py").write_text("value = 3\n")
    if tamper == "missing_evidence":
        store = ArtifactStore(repo / ".gcode/runtime/artifacts")
        (store._objects / row["final_tests"][0]["log"]).unlink()
    rc, approved = call("approve", row["id"])
    expected = (0, "COMPLETED") if tamper == "none" else (3, "BLOCKED")
    assert (rc, approved["stage"]) == expected, approved


def test_sigkill_blocks_unknown_attempt_and_retry_uses_new_workspace(harness):
    model, repo, spec, call = harness
    model.variant = "crash"
    proc = call("start", "--mode", "dontAsk", "--spec", str(spec()), background=True)
    try:
        assert model.arrived.wait(25)
        line = proc.stderr.readline()
        ident = line.split()[-1]
        proc.send_signal(signal.SIGKILL)
        proc.communicate(timeout=5)
        old = set((repo / ".gcode/runtime/worktrees").iterdir())
        rc, stopped = call("resume", ident)
        assert (rc, stopped["stage"]) == (3, "BLOCKED")
        assert stopped["active"]["stage"] == "IMPLEMENT"
        assert old == set((repo / ".gcode/runtime/worktrees").iterdir())
        model.variant = "success"
        rc, done = call("resume", ident, "--retry-interrupted")
        assert (rc, done["stage"]) == (0, "COMPLETED"), done
        assert old < set((repo / ".gcode/runtime/worktrees").iterdir())
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)


def test_store_rejects_illegal_transition_and_stale_compare_and_swap(tmp_path):
    store = WorkflowStore(tmp_path / "runtime.sqlite3")
    original = store.create({"revision": 1})
    with pytest.raises(ValueError, match="illegal"):
        store.change(original, "COMPLETED", "untrusted final")
    accepted = store.change(original, "PLAN", "requirements accepted")
    with pytest.raises(ConflictError):
        store.change(original, "PLAN", "duplicate")
    assert accepted["version"] == 1
    assert len(store.events(original["id"])) == 2


def test_confirmed_worker_is_not_replayed_after_another_worker_fails(harness):
    model, _, spec, call = harness
    model.variant = "partial"
    rc, blocked = call("start", "--mode", "dontAsk", "--spec", str(spec()))
    assert (rc, blocked["stage"]) == (3, "BLOCKED"), blocked
    assert set(blocked["workers"]) == {"a"}
    assert blocked["worker_progress"]["b"]["status"] == "failed"
    model.variant = "team"
    rc, complete = call("resume", blocked["id"])
    assert (rc, complete["stage"]) == (0, "COMPLETED"), complete
    assert complete["workers"]["a"]["id"] == blocked["workers"]["a"]["id"]
    assert model.worker_count == 3


def test_active_pause_reports_worker_and_does_not_pass(harness):
    model, _, spec, call = harness
    model.variant = "pause"
    proc = call("start", "--mode", "dontAsk", "--spec", str(spec()), background=True)
    try:
        assert model.arrived.wait(25)
        ident = proc.stderr.readline().split()[-1]
        _, status = call("status", ident, use_config=False)
        assert status["worker_progress"]["a"]["status"] == "running"
        call("pause", ident, use_config=False)
        stdout, stderr = proc.communicate(timeout=10)
        state = json.loads(stdout)
        assert (proc.returncode, state["stage"]) == (3, "PAUSED"), stderr
        assert state["worker_progress"]["a"]["status"] == "needs_inspection"
        assert "delivery" not in state
        _, terminal = call("cancel", ident, use_config=False)
        assert terminal["stage"] == "CANCELLED"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)


def test_cancel_wins_over_concurrent_failure_and_stale_completion(tmp_path):
    store = WorkflowStore(tmp_path / "runtime.sqlite3")
    row = store.create({"revision": 1, "active": {"id": "in-progress"}})
    store.control(row["id"], "cancel")
    with pytest.raises(ConflictError, match="control"):
        store.change(row, "PLAN", "stale advance", observe_control=True)
    final = store.change(row, "BLOCKED", "worker timed out", clear_control=True)
    assert final["stage"] == "CANCELLED"
    assert final["snapshot"]["active"]["id"] == "in-progress"


@pytest.mark.asyncio
async def test_resuming_after_failed_worker_test_cannot_advance_to_team_test():
    from gcode.workflow.controller import WorkflowController

    runner = WorkflowController.__new__(WorkflowController)
    receipt = {"id": "durable-failed-test", "passed": False, "acceptance_ids": ["AC-001"]}
    runner.data = {"workers": {"a": {"worker_tests": [receipt]}}}
    next_stage = []
    runner.finish = lambda stage, reason, *evidence: next_stage.append((stage, evidence))
    await runner.implement()
    assert next_stage == [("REWORK", ("durable-failed-test",))]
    assert runner.data["feedback"]["acceptance"] == ["AC-001"]

def test_worker_log_scoped_cli_and_readonly_review(harness):
    model, repo, spec, call = harness
    model.variant = "worker_log"
    rc, row = call("start", "--mode", "dontAsk", "--spec", str(spec()))
    assert (rc, row["stage"]) == (0, "COMPLETED"), row
    _, directory = call("worker-log", row["id"], use_config=False)
    entry, = directory["attempts"]
    assert entry["ticket"] == "a"
    rc, log = call("worker-log", row["id"], "a", "--attempt", entry["attempt"], use_config=False)
    assert rc == 0 and log == model.review_log
    assert [e["tool_name"] for e in log["events"]] == ["ReadFile", "WriteFile"]
    assert log["events"][1]["file"] == "a.py"
    assert "value =" not in json.dumps(log)
    rc, missing = call("worker-log", row["id"], "a", "--attempt", "other", use_config=False)
    assert rc and "error" in missing


def test_worker_log_pagination_and_session_isolation(tmp_path):
    from gcode.runtime.tool_ledger import ToolLedger
    from gcode.tools.base import ToolResult
    from gcode.workflow.worker_log import WorkerLog, WorkerLogQuery

    ledger = ToolLedger(tmp_path / "tool-calls.sqlite3")
    ledger.begin("unrelated", "0", "WriteFile", {"file_path": "secret.py"}, "write")
    for i in range(21):
        ledger.begin("own", str(i), "ReadFile", {"file_path": "/work/other.py"}, "read")
        if i < 20:
            ledger.finish("own", str(i), ToolResult(output="private", is_error=i == 1))
    log = WorkerLog(tmp_path, {"worker_logs": [
        {"session": "own", "ticket": "a", "attempt": "1", "actor": "w",
         "workspace": "/work", "files": ["a.py"]}
    ]})
    first = log.read(WorkerLogQuery(ticket="a"))
    last = log.read(WorkerLogQuery(ticket="a", offset=first["next_offset"]))
    assert len(first["events"]) == 20 and len(last["events"]) == 1
    assert last["next_offset"] is None and last["events"][0]["state"] == "dispatching"
    assert first["events"][1]["is_error"]
    assert not any(s in json.dumps([first, last]) for s in ("WriteFile", "private", "other.py"))
