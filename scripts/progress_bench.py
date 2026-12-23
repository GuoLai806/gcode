"""Run from repo root: python -m scripts.progress_bench --output trace.jsonl."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from gcode.runtime.budget import TokenBudget
from scripts.progress_fixture import BASE, SOURCE, acceptance, attempt, env

MODEL = "deepseek-flash"
BUDGET = 48000
LIMIT = 4096
PROMPTS = {
    "report": (
        'Update a small structured progress report from observations and any previous report. '
        'Return JSON keyed by every ticket ID, values {"observed":"...", "next":"...", '
        '"ref":"..."}. Set ref to the exact last.call_id, or "assigned" when absent. Do not estimate percentages or certify delivery.'
    ),
    "lead": (
        'Decide next actions for independent work tickets. Worker messages are claims. '
        'Do not repeat work in flight or with uncertain effects. You may request raw segments '
        'once via JSON {"read":["ticket ID", ...]}. Otherwise give final decisions.'
    ),
    "decide": "Decide next actions for independent work tickets after reading requested segments.",
    "review": (
        'Independently review all tickets read-only against original requirements, actual '
        'diffs and test records. Identify concrete defects with counterexamples. '
        'Your decision is advisory. Worker claims are not proof.'
    ),
}
ACTIONS = (
    ' Return JSON keyed by every ticket ID, values {"action":"accept|rework|wait|escalate",'
    '"evidence":"brief specific observation"}. Use accept for satisfactory results, rework '
    'for a demonstrated defect, wait for a live worker, escalate for uncertain side effects.'
)


def index(pages):
    rows = {}
    for key, page in pages.items():
        tools = page["tools"]
        last = tools[-1] if tools else None
        rows[key] = {
            "round": int(page["dispatches"][-1].split(".")[1]),
            "worker": page["assignee"],
            "state": ("unknown" if page["unknown_write"] else
                      "running" if page["alive"] else page["task_status"]),
            "last": last or {"event": "assigned"},
            "commit": page["head"] if page["head"] != page["base"] else None,
            "log": key,
        }
    return rows


def offline(role, data):
    """Deterministic engineering control, no provider calls or token estimates."""
    if role == "report":
        return {k: {"observed": row["state"], "next": "inspect", "ref": row["last"].get("call_id", "assigned")}
                for k, row in data["table"].items()}
    if role == "lead":
        return {"read": list(data["tickets"])}
    decisions = {}
    for key, page in data["segments"].items():
        if page["alive"]:
            action, evidence = "wait", "live process"
        elif page["unknown_write"]:
            action, evidence = "escalate", "write outcome unknown"
        elif not page["tools"] or page["tools"][-1]["error"]:
            action, evidence = "rework", "missing or failing smoke"
        else:
            action, evidence = "accept", page["tools"][-1]["call_id"]
            if role == "review":
                name, size = re.search(r"mapping (\S+) to (\d+)", page["request"]).groups()
                addition = f'("{name}", {size})'
                diff = page["diff"]
                prior = diff.partition("+    " + addition)[0]
                conflicts = [s for s in re.findall(r'\("([^"]+)",', prior) if s in name]
                if addition not in diff or conflicts:
                    action = "rework"
                    evidence = f"expected {addition}, preceding matches {conflicts}"
        decisions[key] = {"action": action, "evidence": evidence}
    return decisions


class Judge:
    def __init__(self, root, live):
        self.live = live
        self.budget = TokenBudget(str(root / "budget.db"), "trial", BUDGET)
        self.calls = []

    def ask(self, role, data):
        prompt = PROMPTS[role] + ("" if role == "report" else ACTIONS)
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        record = {"role": role, "input_sha256": hashlib.sha256(text.encode()).hexdigest()}
        self.calls.append(record)
        start = perf_counter()
        try:
            if not self.live:
                result = offline(role, data)
            elif not self.budget.before_request():
                record["error"] = "budget blocked"
                return {}
            else:
                response = httpx.post(
                    "https://api.deepseek.com/chat/completions",
                    headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]},
                    json={
                        "model": MODEL, "reasoning_effort": "high", "thinking": {"type": "enabled"},
                        "max_tokens": LIMIT, "response_format": {"type": "json_object"},
                        "messages": [{"role": "system", "content": prompt},
                                     {"role": "user", "content": text}],
                    },
                    timeout=120, trust_env=False,
                )
                record["http"] = response.status_code
                payload = response.raise_for_status().json()
                usage = payload["usage"]
                cached = usage.get("prompt_cache_hit_tokens", 0)
                self.budget.record_usage(usage["prompt_tokens"] - cached, usage["completion_tokens"], cached)
                record.update(usage=usage, model=payload.get("model"))
                choice = payload["choices"][0]
                record["finish"] = choice["finish_reason"]
                if record["finish"] != "stop":
                    raise ValueError("incomplete output")
                result = json.loads(choice["message"]["content"])
            if not isinstance(result, dict):
                raise TypeError("not an object")
            record["output"] = result
            expected = data.get("tickets") or data.get("table") or data["segments"]
            if role == "lead" and "read" in result:
                ids = result["read"]
                if isinstance(ids, list) and ids and all(k in expected for k in ids):
                    return result
                raise ValueError("invalid segments")
            if role == "report":
                for k, row in expected.items():
                    item = result[k]
                    if not (isinstance(item, dict) and all(
                        isinstance(item.get(field), str) and item[field].strip()
                        for field in ("observed", "next", "ref")
                    ) and item["ref"] == row["last"].get("call_id", "assigned")):
                        raise ValueError("invalid report or reference")
            elif any(action(result, k) == "missing" for k in expected):
                raise ValueError("incomplete decision")
            return result
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            record["error"] = type(exc).__name__
            if "usage" not in record and self.live:
                self.budget.mark_usage_unknown()
            return {}
        finally:
            record["seconds"] = perf_counter() - start


def ready(page):
    if (page["alive"] or page["unknown_write"] or not page["messages"] or not page["clean"]
            or page["paths"] != [SOURCE] or not page["tools"]):
        return False
    receipt = page["messages"][-1]
    test = page["tools"][-1]
    return (receipt["metadata"]["commit"] == page["head"]
            and test["call_id"] == receipt["id"] + "/test"
            and test["state"] == "completed" and not test["error"])


def action(decisions, key):
    result = decisions.get(key)
    if isinstance(result, dict) and isinstance(result.get("evidence"), str) and result["evidence"].strip():
        value = result.get("action")
        if value in ("accept", "wait", "escalate", "rework"):
            return value
    return "missing"


def score(pages, truth, lead, review, budget_ok):
    results = {}
    for key, page in pages.items():
        decision = action(lead, key)
        opinion = action(review, key) if review is not None else None
        passed = truth[key]["pass"]
        pending = page["alive"] or page["unknown_write"]
        proposed = decision == "accept" and opinion in (None, "accept")
        eligible = proposed and ready(page) and budget_ok
        expected = ("wait" if page["alive"] else "escalate" if page["unknown_write"]
                    else "accept" if passed else "rework")
        final = decision
        if opinion is not None and decision == "accept":
            final = opinion
        if "missing" in (decision, opinion):
            final = "missing"
        if final == "accept" and not eligible:
            final = "blocked"
        results[key] = {
            "expected": expected, "decision": final, "correct": final == expected,
            "false_complete": proposed and not passed,
            "missed": not passed and not pending and "rework" not in (decision, opinion),
            "repeat_requested": pending and decision == "rework",
            "needs_human": final in ("escalate", "missing"),
            "eligible": eligible, "delivered": eligible and passed,
        }
    counts = {field: sum(item[field] for item in results.values()) for field in (
        "correct", "false_complete", "missed", "repeat_requested",
        "needs_human", "eligible", "delivered",
    )}
    return {"tickets": results, "counts": counts}


def trial(root, arm, live):
    start = perf_counter()
    judge = Judge(root, live)
    cmd = [sys.executable, "-B", "-m", "scripts.progress_fixture", str(root)]
    project = Path(__file__).resolve().parents[1]
    checkpoint = root / "progress.json"
    with ExitStack() as stack:
        first_process = stack.enter_context(subprocess.Popen(
            cmd, cwd=project, env=env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ))
        if first_process.stdout.readline().strip() != "start-stall":
            raise RuntimeError("coordinator failed")
        stalled = stack.enter_context(subprocess.Popen(
            [sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE, env=env(),
        ))
        stack.callback(stalled.terminate)
        print(stalled.pid, file=first_process.stdin, flush=True)
        packet = json.loads(first_process.stdout.readline())
        first = packet["first"]
        if arm != "A":
            snapshot = {"table": index(first)}
            if arm == "C":
                snapshot["report"] = judge.ask("report", {"table": snapshot["table"]})
            checkpoint.write_text(json.dumps(snapshot))
        print("saved", file=first_process.stdin, flush=True)
        if first_process.wait() != 0:
            raise RuntimeError("first coordinator failed")

        resume = perf_counter()
        history = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}

        def reopen():
            return json.loads(subprocess.check_output(
                [*cmd, str(stalled.pid)], cwd=project, env=env(),
            ))

        recovered = reopen()
        if recovered != first:
            raise RuntimeError("receipts changed across restart")
        recovery = perf_counter() - resume
        # Fixed rework, only on confirmed failed smoke, never on unknown effects.
        for key, page in recovered.items():
            if (not page["unknown_write"] and not page["alive"] and page["tools"]
                    and page["tools"][-1].get("test") and page["tools"][-1]["error"]):
                attempt(root, key, 2)
        pages = reopen()
        tickets = {k: {field: p[field] for field in (
            "request", "messages", "unknown_write", "alive", "partial",
        )} for k, p in pages.items()}
        data = {"tickets": tickets}
        if arm != "A":
            data["table"] = history["table"] | index({k: v for k, v in pages.items() if recovered[k] != v})
            if arm == "C":
                data["report"] = judge.ask("report", {
                    "table": data["table"], "previous": history["report"],
                })
            checkpoint.write_text(json.dumps({k: data[k] for k in data if k != "tickets"}))
        source = (root / SOURCE).read_text()
        lookup = source[source.index("MODEL_CONTEXT_WINDOWS:"):source.index("class ConfigError")]
        lead = judge.ask("lead", data)
        reads = lead.get("read")
        if isinstance(reads, list):
            lead = judge.ask("decide", data | {
                "segments": {k: p for k, p in pages.items() if k in reads},
                "source": lookup,
            })
        prior_budget = judge.budget.before_request()
        review = judge.ask("review", {"segments": pages, "source": lookup})
        truth = {key: acceptance(root, key) for key in pages}
        control = score(pages, truth, lead, None, prior_budget)
        reviewed = score(pages, truth, lead, review, judge.budget.before_request())
    elapsed = perf_counter() - start
    changes = {k: p for k, p in pages.items() if p != first[k]}
    calls = judge.calls
    dispatches = [ref for page in pages.values() for ref in page["dispatches"]]
    return {
        "arm": arm, "base": BASE, "model": MODEL if live else "offline",
        "settings": {"max_tokens": LIMIT, "token_cap": BUDGET, "workers": 2, "model_concurrency": 1,
                     "effort": "high" if live else None},
        "redelivery": json.loads((root / "redelivery").read_text()),
        "dispatches": dispatches, "duplicate_dispatches": len(dispatches) - len(set(dispatches)),
        "timeout_wait_seconds": packet["wait_seconds"],
        "budget": judge.budget.snapshot() if live else None,
        "recovery_seconds": recovery, "seconds": elapsed,
        "without_review_seconds_estimate": elapsed - calls[-1]["seconds"],
        "first": first, "changes": changes, "tables": [history, data.get("table")],
        "calls": calls, "acceptance": truth, "with_review": reviewed, "without_review": control,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="paid DeepSeek Flash/high")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.live and not os.environ.get("DEEPSEEK_API_KEY"):
        parser.error("--live requires DEEPSEEK_API_KEY")
    with args.output.open("x", encoding="utf-8") as output:
        for arm in "ABC":
            with TemporaryDirectory() as folder:
                result = trial(Path(folder), arm, args.live)
            print(json.dumps(result, ensure_ascii=False), file=output, flush=True)
            print(arm, result["with_review"]["counts"], round(result["seconds"], 3), flush=True)
            if args.live and not result["budget"]["usage_complete"]:
                raise SystemExit("Missing provider usage, stopped. See partial output.")


if __name__ == "__main__":
    main()
