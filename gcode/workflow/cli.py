from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from gcode.client import create_client
from gcode.config import load_config
from gcode.permissions import PermissionMode
from gcode.runtime.artifacts import ArtifactStore
from gcode.runtime.budget import TokenBudget

from .worker_log import WorkerLog, WorkerLogQuery
from .controller import WorkflowController
from .models import Spec
from .repository import Repository, WorkflowBlocked
from .roles import Roles, load_stage_skills
from .store import HOLD, TERMINAL, WorkflowStore


def parser():
    cli = argparse.ArgumentParser(prog="gcode workflow", description="Durable, opt-in development workflow")
    sub = cli.add_subparsers(dest="action", required=True)
    start = sub.add_parser("start", help="start and run a development workflow")
    start.add_argument("--spec", type=Path, required=True)
    from gcode.__main__ import _positive_tokens
    start.add_argument("--max-total-tokens", type=_positive_tokens, default=1_000_000)
    for action in ("start", "resume", "approve", "revise"):
        cmd = start if action == "start" else sub.add_parser(action)
        if action != "start":
            cmd.add_argument("id")
        cmd.add_argument("--config", type=Path, help="explicit provider config")
        cmd.add_argument("--mode", choices=[m.value for m in PermissionMode])
        if action == "resume":
            cmd.add_argument("--retry-interrupted", action="store_true",
                             help="after manual reconciliation, start a fresh attempt without replaying the old workspace")
        if action == "revise":
            cmd.add_argument("--spec", type=Path, required=True)
    for action in ("status", "pause", "cancel", "artifact"):
        cmd = sub.add_parser(action)
        cmd.add_argument("id")
        if action == "status":
            cmd.add_argument("--events", action="store_true")
        if action == "artifact":
            cmd.add_argument("artifact_id")
    log = sub.add_parser("worker-log", help="list attempts or read a ticket’s tool events")
    log.add_argument("id")
    log.add_argument("ticket", nargs="?")
    log.add_argument("--attempt")
    log.add_argument("--offset", type=int, default=0)
    return cli


def spec_from(path):
    raw = path.read_bytes()
    if len(raw) > 128_000:
        raise ValueError("workflow spec is larger than 128 KB")
    return Spec.model_validate(yaml.safe_load(raw)), raw


def provider_snapshot(provider):
    endpoint = urlsplit(provider.base_url)
    if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise ValueError("provider endpoint must not carry credentials or query parameters")
    return {"name": provider.name, "model": provider.model, "protocol": provider.protocol,
            "endpoint": provider.base_url, "thinking": provider.thinking,
            "output_ceiling": provider.get_max_output_tokens()}


def initial(spec, raw, repo, provider, mode, limit, *, revision=1, deadline=None):
    base = repo.clean_source()
    repo.check_test_paths(base, spec.tests)
    skills = load_stage_skills(spec, repo.root)
    artifacts = ArtifactStore(repo.runtime / "artifacts")
    return {
        "spec": spec.model_dump(), "request_artifact": artifacts.put(raw)["artifact_id"],
        "skills": skills, "base": base, "provider": provider_snapshot(provider),
        "permission_mode": mode.value, "token_limit": limit, "revision": revision,
        "round": 0, "workers": {}, "active": None, "received": [],
        "deadline": deadline if deadline is not None else time.time() + spec.timeout_seconds,
    }


def budget_for(repo, row):
    return TokenBudget(repo.runtime / "token-budget.sqlite3", row["id"], row["snapshot"]["token_limit"])


def runtime_directory(root):
    base = root / ".gcode" / "runtime"
    if base.resolve() != base:
        raise WorkflowBlocked("workflow runtime directory must not be a symlink")
    return base


def output(row, store, repo, *, events=False):
    result = {k: v for k, v in row.items() if k != "snapshot"}
    snap = row["snapshot"]
    for key in ("revision", "active", "round", "reason", "questions", "workers", "worker_progress", "delivery",
                "feedback", "request_artifact", "requirements", "plan", "provider",
                "held_stage", "final", "final_tests", "final_review"):
        if key in snap:
            result[key] = snap[key]
    result["acceptance_ids"] = [c["id"] for c in snap["spec"]["acceptance"]]
    result["budget"] = budget_for(repo, row).snapshot()
    if events:
        result["events"] = store.events(row["id"])
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


def set_control(args, store, repo):
    row = store.control(args.id, args.action)
    if row["stage"] in TERMINAL:
        return row
    try:
        with repo.lock():
            row = store.get(args.id)
            if row["control"]:
                target = "CANCELLED" if row["control"] == "cancel" else "PAUSED"
                row = store.change(row, target, "operator requested " + row["control"],
                                   actor="operator", clear_control=True)
    except WorkflowBlocked:
        # The active process observes the durable request and settles its work.
        return store.get(args.id)
    return row


def main(argv):
    args = parser().parse_args(argv)
    try:
        root = Path.cwd().resolve()
        repo = Repository(root, runtime_directory(root))
        if Path(repo.git("rev-parse", "--show-toplevel").strip()).resolve() != root:
            raise WorkflowBlocked("run workflow commands at the Git worktree root")
        if args.action != "start" and not (repo.runtime / "runs.sqlite3").exists():
            raise WorkflowBlocked("no workflow database in this repository")
        store = WorkflowStore(repo.runtime / "runs.sqlite3")
        if args.action == "worker-log":
            log = WorkerLog(repo.runtime, store.get(args.id)["snapshot"])
            result = log.read(WorkerLogQuery(ticket=args.ticket, attempt=args.attempt, offset=args.offset))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int("error" in result)
        if args.action == "status":
            output(store.get(args.id), store, repo, events=args.events)
            return 0
        if args.action == "artifact":
            store.get(args.id)
            data = ArtifactStore(repo.runtime / "artifacts").get(args.artifact_id)
            sys.stdout.buffer.write(data)
            return 0
        if args.action in {"pause", "cancel"}:
            output(set_control(args, store, repo), store, repo)
            return 0

        with repo.lock():
            row = None if args.action == "start" else store.get(args.id)
            if row is not None and row["stage"] in TERMINAL:
                output(row, store, repo)
                return 0 if row["stage"] == "COMPLETED" else 3
            # Only operations requiring fresh model calls need a usable API key.
            config = load_config(args.config)
            provider = config.providers[0]
            mode = PermissionMode(args.mode or (row["snapshot"]["permission_mode"] if row else config.permission_mode))
            if args.action == "start":
                spec, raw = spec_from(args.spec)
                create_client(provider)  # Validate credentials/config before creating a durable run.
                row = store.create(initial(spec, raw, repo, provider, mode, args.max_total_tokens))
                print("workflow ID " + row["id"], file=sys.stderr, flush=True)
            else:
                old = row["snapshot"]
                if provider_snapshot(provider) != old["provider"]:
                    raise WorkflowBlocked("restore the workflow's original provider configuration")
                if mode.value != old["permission_mode"]:
                    raise WorkflowBlocked("workflow permission mode is fixed at creation")
                if args.action == "revise":
                    if old["active"]:
                        raise WorkflowBlocked("reconcile the interrupted attempt before revising")
                    repo.clean_source(old["base"])
                    spec, raw = spec_from(args.spec)
                    data = initial(spec, raw, repo, provider, mode, old["token_limit"],
                                   revision=old["revision"] + 1, deadline=old["deadline"])
                    row = store.change(row, "REQUIREMENTS", "operator revised the requirements",
                                       actor="operator", snapshot=data,
                                       evidence=[data["request_artifact"]], observe_control=True)
            budget = budget_for(repo, row)
            client = None if args.action == "approve" else create_client(provider)
            roles = Roles(repo, provider, client, mode, budget, row["id"])
            controller = WorkflowController(store, repo, roles, row)
            if args.action == "approve":
                if row["stage"] != "AWAITING_APPROVAL" or row["snapshot"]["active"]:
                    raise WorkflowBlocked("workflow is not ready for approval")
                if not budget.before_request() or time.time() >= row["snapshot"]["deadline"]:
                    raise WorkflowBlocked("workflow budget exhausted or time limit reached")
                try:
                    delivery = controller.gate()
                    controller.save("COMPLETED", "operator approved verified local delivery",
                                    actor="operator", evidence=[delivery["diff"], delivery["review"]])
                except (WorkflowBlocked, OSError, ValueError, KeyError) as exc:
                    controller.hold("BLOCKED", f"approval failed: {exc}")
                row = controller.row
            else:
                row = asyncio.run(controller.run(getattr(args, "retry_interrupted", False)))
            output(row, store, repo)
            return 0 if row["stage"] == "COMPLETED" else 3
    except (ValueError, yaml.YAMLError, OSError, RuntimeError) as exc:
        # API/config validation uses redacted model and role metadata, never the credential.
        if args.action in {"start", "revise"} and type(exc).__name__ == "ValidationError":
            print("invalid workflow spec: " + str(exc.error_count()) + " validation error(s)", file=sys.stderr)
        else:
            print(f"Workflow stopped: {exc}", file=sys.stderr)
        return 2
