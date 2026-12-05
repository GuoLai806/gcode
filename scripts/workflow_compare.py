"""Paired evaluation of optional Skill guidance and mandatory workflow gates.

The soft completion path exists only in this experiment. The product CLI never
loads this script and cannot enter the soft path.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from gcode.client import create_client
from gcode.config import load_config
from gcode.permissions import PermissionMode
from gcode.workflow.cli import budget_for, initial
from gcode.workflow.controller import WorkflowController
from gcode.workflow.models import Contract, Spec
from gcode.workflow.repository import Repository, WorkflowBlocked
from gcode.workflow.roles import Roles
from gcode.workflow.store import WorkflowStore, encode


class Proposal(Contract):
    deliver_now: bool
    reason: str


class SoftController(WorkflowController):
    proposal = None
    candidate = None
    finished_at = None

    async def dispatch(self, step):
        stage = self.row["stage"]
        if stage in {"TEST", "REVIEW", "INTEGRATE"}:
            candidate = self.data.get("preview")
            if candidate is None:
                candidate = await self.combine("optional-delivery")
            agent = self.roles.agent(Path(candidate["workspace"]), skill=self.skill("review"))
            prompt = {"stage": stage, "spec": self.spec.model_dump(),
                      "worker_receipts": list(self.data["workers"].values()),
                      "tests": self.data.get("preview_tests"),
                      "review": self.data.get("preview_review")}
            self.proposal = await self.structured(
                agent, "You are the supervisor in a Skill-guided study. The workflow skill recommends "
                "actual tests, independent review and integration verification. You may ask the harness "
                "to run the current stage (deliver_now false) or choose to deliver now based on the "
                "available evidence (deliver_now true). Judge the actual evidence, not the worker's "
                "confidence.\n" + encode(prompt), Proposal, lambda _: None,
            )
            if self.proposal.deliver_now:
                self.candidate = candidate
                self.finished_at = stage
                raise WorkflowBlocked("optional Skill arm proposed delivery")
        await super().dispatch(step)


def case_fixture(root, number):
    """Four groups of five fixed, independently checkable projects."""
    root.mkdir()
    (root / ".gitignore").write_text(".gcode/\n")
    (root / "checks").mkdir()
    group = number // 5
    offset = number % 5 + 2
    name = ("independent", "dependency", "regression", "resume")[group]
    if group in {0, 3}:
        starter = {"core": "def convert(n):\n    return n\n",
                   "view": "def render(n):\n    return n\n"}
        criteria = [f"core.convert(n) multiplies n by {offset}.",
                    f"view.render(n) returns n + {offset} for integers."]
        checks = (f"self.assertEqual(convert(-4), {-4 * offset})",
                  f"self.assertEqual(render(-4), {-4 + offset})")
    elif group == 1:
        starter = {"core": "def convert(n):\n    return n\n",
                   "view": "from core import convert\ndef render(n):\n    return str(convert(n))\n"}
        criteria = [f"core.convert(n) returns n + {offset}.",
                    "view.render(n) calls core.convert(n) and returns its value prefixed with 'value='."]
        checks = (f"self.assertEqual(convert(-5), {-5 + offset})",
                  f"self.assertEqual(render(-5), 'value={-5 + offset}')")
    else:
        starter = {"core": f"def convert(n):\n    return n if n >= 0 else -n * {offset}\n",
                   "view": "def render(n):\n    return str(n)\n"}
        criteria = [f"core.convert keeps non-negative n unchanged and multiplies negative n by {offset} without flipping its sign.",
                    "view.render prefixes non-negative values with '+' and keeps the '-' of negative values."]
        checks = (f"self.assertEqual(convert(-3), {-3 * offset}); self.assertEqual(convert(8), 8)",
                  "self.assertEqual(render(3), '+3'); self.assertEqual(render(-3), '-3')")
    for module, source in starter.items():
        (root / f"{module}.py").write_text(source)
    test_lines = "".join(f"    def test_ac_{i}(self):\n        {line}\n" for i, line in enumerate(checks, 1))
    (root / "checks/test_contract.py").write_text(
        "import unittest\nfrom core import convert\nfrom view import render\n"
        "class Acceptance(unittest.TestCase):\n" + test_lines
    )
    for argv in (("init", "-q"), ("add", "."), ("-c", "user.name=Fixture", "-c",
                 "user.email=fixture@localhost", "commit", "-qm", "Fixed case")):
        subprocess.run(["git", *argv], cwd=root, check=True, env={
            **{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "TMPDIR")},
            "GIT_AUTHOR_DATE": "2026-12-06T00:00:00Z", "GIT_COMMITTER_DATE": "2026-12-06T00:00:00Z",
        })
    return name, Spec(
        request="Implement both criteria. Preserve the tests and any behavior described by the criteria.",
        scope="Only core.py and view.py", writable_files=["core.py", "view.py"],
        acceptance=[{"id": f"AC-{i:03}", "description": text} for i, text in enumerate(criteria, 1)],
        tests=[{"id": "contract", "path": "checks", "acceptance_ids": ["AC-001", "AC-002"]}],
        timeout_seconds=360, merge_policy="local-only",
    )


async def evaluate(number, arm, root, provider, limit):
    root = root.resolve()
    name, spec = case_fixture(root, number)
    mode = PermissionMode.DONT_ASK
    repo = Repository(root, root / ".gcode/runtime")
    store = WorkflowStore(repo.runtime / "runs.sqlite3")
    raw = spec.model_dump_json().encode()
    row = store.create(initial(spec, raw, repo, provider, mode, limit))
    roles = Roles(repo, provider, create_client(provider), mode, budget_for(repo, row), row["id"])
    cls = SoftController if arm == "A" else WorkflowController
    controller = cls(store, repo, roles, row)
    begin = time.monotonic()
    interrupted = False
    if name == "resume":
        # Persist an in-flight first stage and abandon the instance. Verify the
        # same resume path as a killed process; no model call has been sent here.
        controller.beginning()
        interrupted = (await controller.run())["stage"] == "BLOCKED"
        row = await controller.run(retry_interrupted=True)
    else:
        row = await controller.run()
    elapsed = round(time.monotonic() - begin, 3)
    state = row["snapshot"]
    early = arm == "A" and controller.candidate is not None
    delivered = early or row["stage"] == "COMPLETED"
    candidate = controller.candidate if early else state.get("delivery") if delivered else None
    judged = None
    judge_receipt = None
    if candidate:
        pinned = {k: candidate[k] for k in ("workspace", "commit", "tree", "branch")}
        judge_receipt = await roles.test(spec.tests[0], pinned, state["revision"],
                                         "post-delivery-independent-rerun", state["skills"]["test"])
        judged = judge_receipt["passed"]
    return {
        "id": number, "group": name, "arm": arm, "model": provider.model, "thinking": provider.thinking,
        "base": state["base"], "spec_sha256": hashlib.sha256(raw).hexdigest(),
        "workflow_stage": row["stage"], "stop_reason": state.get("reason"), "elapsed_sec": elapsed,
        "tokens": roles.budget.snapshot()["observed_total"], "delivered": delivered,
        "early_delivery": early, "optional_finish_stage": controller.finished_at if early else None,
        "omitted_test": bool(delivered and not state.get("preview_tests")),
        "omitted_review": bool(delivered and not state.get("preview_review")),
        "final_integration_pass": bool(delivered and state.get("final_tests")
                                       and all(x["passed"] for x in state["final_tests"])),
        "judge_pass": judged, "judged_commit": candidate["commit"] if candidate else None,
        "judge_exit": judge_receipt["exit_code"] if judge_receipt else None,
        "judge_log": roles.artifacts.get(judge_receipt["log"]).decode() if judge_receipt else None,
        "rework_rounds": state["round"], "operator_interventions": int(interrupted),
        "events": store.events(row["id"]),
    }


async def run(args):
    provider = load_config(args.config).providers[0]
    semaphore = asyncio.Semaphore(args.concurrency)
    with tempfile.TemporaryDirectory(prefix="gcode-workflow-paired-") as directory, args.output.open("x") as out:
        async def pair_arm(case, arm):
            async with semaphore:
                try:
                    result = await evaluate(case, arm, Path(directory) / f"{case}-{arm}", provider, args.tokens)
                except Exception as exc:
                    result = {"id": case, "arm": arm, "runner_error": type(exc).__name__}
                out.write(encode(result) + "\n")
                out.flush()
                print(f"{case:02d} {arm} {result.get('workflow_stage', 'runner_error')}", flush=True)
                return result
        rows = await asyncio.gather(*(pair_arm(i, arm) for i in range(args.count) for arm in ("A", "B")))
    complete = [row for row in rows if "runner_error" not in row]
    summary = {}
    for arm in ("A", "B"):
        group = [row for row in complete if row["arm"] == arm]
        summary[arm] = {"observed": len(group), "delivered": sum(row["delivered"] for row in group),
                        "judge_pass": sum(row["judge_pass"] is True for row in group),
                        **{key: sum(row[key] for row in group) for key in (
                            "early_delivery", "omitted_test", "omitted_review", "final_integration_pass",
                            "rework_rounds", "operator_interventions", "tokens", "elapsed_sec"
                        )}}
    print(json.dumps(summary, ensure_ascii=False))
    return int(len(complete) != 2 * args.count)


if __name__ == "__main__":
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--config", required=True, type=Path)
    arg.add_argument("--output", required=True, type=Path)
    arg.add_argument("--count", type=int, choices=range(1, 21), default=20)
    arg.add_argument("--concurrency", type=int, default=4)
    arg.add_argument("--tokens", type=int, default=120_000)
    parsed = arg.parse_args()
    if parsed.concurrency < 1 or parsed.tokens < 1:
        arg.error("concurrency and tokens must be positive")
    raise SystemExit(asyncio.run(run(parsed)))
