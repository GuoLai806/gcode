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
            data = json.loads(user.split("\n", 1)[1])
            letter = data["ticket"]["id"]
            if last_tool != "ReadFile":
                self.worker_count += 1
                self.toolcalls += 1
                return None, ("ReadFile", {"file_path": f"{letter}.py"})
            self.arrived.set()
            if self.variant == "crash":
                time.sleep(2)
            wrong = self.variant == "always_bad" or (self.variant == "rework" and self.worker_count == 1)
            target = "../unsafe.py" if self.variant == "scope" else f"{letter}.py"
            self.toolcalls += 1
            return None, ("WriteFile", {"file_path": target, "content": f"value = {0 if wrong else 2}\n"})
        if user.startswith("Independently review"):
            data = json.loads(user.split("\n")[1])
            if self.variant == "invalid":
                return "PASS", None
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
        return ["AC-001", "AC-002"] if self.variant == "team" else ["AC-001"]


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
        if model.variant == "team":
            (repo / "checks/test_b.py").write_text((repo / "checks/test_a.py").read_text().replace("from a", "from b"))
            git(repo, "add", "checks/test_b.py")
            git(repo, "commit", "-qm", "add B acceptance")
        specpath.write_text(yaml.safe_dump({
            "request": "Make each module expose value 2.", "scope": "approved files only",
            "acceptance": [{"id": ac, "description": f"value for {ac} is 2"} for ac in model.ac()],
            "writable_files": ["a.py", "b.py"] if model.variant == "team" else ["a.py"],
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
    assert row["final_review"]["reviewer_id"] not in {r["actor"] for r in row["workers"].values()}
    assert (repo / "a.py").read_text() == "value = 1\n"
    assert "value = 2" in git(repo, "show", f"{row['delivery']['commit']}:a.py")
    _, status = call("status", row["id"], "--events", use_config=False)
    stages = list(dict.fromkeys(e["target"] for e in status["events"]))
    assert stages == ["REQUIREMENTS", "PLAN", "IMPLEMENT", "TEST", "REVIEW",
                      "INTEGRATE", "DELIVERY_GATE", "COMPLETED"]


@pytest.mark.parametrize(("variant", "reason"), [
    ("always_bad", "maximum rework"),
    ("invalid", "schema"),
    ("scope", "permission denied"),
    ("inconsistent", "maximum rework"),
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
