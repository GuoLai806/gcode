"""Three-way paired progress trial. See docs/development/issue-3-progress/hard/protocol.md."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import time

WIDTH = 3
PROTOCOL = "atcoder-progress-v1"
ASK_LIMIT = 8192


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def pin(path, value):
    if not path.exists():
        save(path, value)
    if read(path) != value:
        raise RuntimeError(f"Changed experiment input: {path}")


class Trial:
    def __init__(self, args, judge, worker, *, mode="live"):
        self.judge, self.worker = judge, worker
        self.data = args.data
        self.root = args.out / args.split
        self.root.mkdir(parents=True, exist_ok=True)
        keys = read(self.data / (args.split + ".json"))
        if not keys or len(keys) != len(set(keys)):
            raise ValueError("Expected unique problem IDs")
        self.cases = {}
        for i, key in enumerate(keys, 1):
            case = judge.public_case(self.data, key)
            if case["id"] != key or set(case) != {"id", "title", "statement", "public"}:
                raise ValueError("Invalid public problem")
            self.cases[f"{i:03}"] = case
        pin(self.root / "manifest.json", {
            "protocol": PROTOCOL, "mode": mode, "keys": keys, "width": WIDTH,
            "cases": {t: digest(c) for t, c in self.cases.items()},
        })
        self.blocked = False

    async def step(self, name, request, invoke):
        """Claim once before dispatch. Interrupted or ambiguous work is never reissued."""
        folder = self.root / name
        signature = digest(request)
        receipt = folder / "result.json"
        if receipt.is_file():
            result = read(receipt)
            if result["_meta"]["request"] != signature:
                raise RuntimeError(f"Input mismatch for {name}")
        else:
            if self.blocked and not name.endswith("/samples"):
                raise RuntimeError("Account unavailable, stopped new dispatches")
            try:
                folder.mkdir(parents=True)
            except FileExistsError:
                raise RuntimeError(f"Pending or unknown: {name}. Inspect before proceeding.") from None
            start = time.time()
            tick = time.monotonic()
            save(folder / "pending.json", {"request": signature, "start": start})
            try:
                result = await invoke(folder)
            except Exception as exc:
                save(folder / "failure.json", {"error": type(exc).__name__,
                                               "seconds": time.monotonic() - tick})
                raise
            result["_meta"] = {"start": start, "seconds": time.monotonic() - tick,
                               "request": signature}
            save(receipt, result)
            (folder / "pending.json").unlink()
            print(name, result["status"], result.get("tokens"), flush=True)
        if any(c.get("status") in ("http_401", "http_402") or c.get("http") in (401, 402)
               for c in [result, *result.get("calls", [])]):
            self.blocked = True
        return result

    async def grade(self, ticket, source, private=False):
        case = self.cases[ticket]
        signature = digest([case, source])
        group = "hidden" if private else "samples"

        async def run(folder):
            if not source.strip():
                return {"status": "no_source", "passed": False, "seconds": 0}
            return await asyncio.to_thread(
                self.judge.grade, self.data, case["id"], source, private=private
            )

        name = f"{group}/{signature}" if private else f"shared/{ticket}/samples"
        return await self.step(name, signature, run)

    async def solve(self, ticket, arm="shared", prior="", feedback=""):
        case = self.cases[ticket]

        async def run(folder):
            work = folder / "work"
            work.mkdir(mode=0o700)
            return await self.worker.solve(case, work, prior=prior, feedback=feedback)

        name = f"{arm}/{ticket}/solve"
        answer = await self.step(name, [case, prior, feedback], run)
        source = answer.get("source", "")
        samples = await self.grade(ticket, source)
        return {"answer": answer, "samples": samples}

    async def run(self, stage, arm):
        tickets = list(self.cases)
        for i in range(0, len(tickets), WIDTH):
            batch = tickets[i:i + WIDTH]
            if stage == "initial":
                await asyncio.gather(*(self.solve(t) for t in batch))
            if self.blocked:
                raise RuntimeError("Account unavailable, stopped new dispatches")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--split", choices=["pilot", "formal"], required=True)
    parser.add_argument("--stage", choices=["initial"], required=True)
    args = parser.parse_args()
    from scripts import hard_judge, hard_worker
    asyncio.run(Trial(args, hard_judge, hard_worker).run(args.stage, None))


if __name__ == "__main__":
    main()
