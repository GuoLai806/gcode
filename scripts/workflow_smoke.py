"""Run the installed workflow CLI against disposable, synthetic Git fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from gcode.runtime.artifacts import ArtifactStore


def fixture(root, workers):
    root.mkdir()
    (root / ".gitignore").write_text(".gcode/\n")
    tests = root / "checks"
    tests.mkdir()
    spec = {
        "request": "Implement the two small independent changes described by the acceptance criteria. "
                   "Keep each change separate, leave test files intact.",
        "scope": "Only the named Python source modules.",
        "non_goals": ["Changes to the tests or package layout"],
        "acceptance": [],
        "writable_files": [],
        "tests": [{"id": "acceptance", "path": "checks", "acceptance_ids": []}],
        "max_workers": workers,
        "merge_policy": "local-only",
        "timeout_seconds": 360,
    }
    for index, (module, operation, expected) in enumerate(
        [("pricing", "value * 2", 14), ("shipping", "value + 3", 10)], 1
    ):
        ac = f"AC-{index:03d}"
        name = f"{module}.py"
        (root / name).write_text("def calculate(value):\n    return value\n")
        (tests / f"test_{module}.py").write_text(
            f"import unittest\nfrom {module} import calculate\n\n"
            f"class Acceptance(unittest.TestCase):\n"
            f"    def test_calculate(self):\n        self.assertEqual(calculate(7), {expected})\n"
            f"        self.assertEqual(calculate(-2), {(-4 if index == 1 else 1)})\n"
        )
        spec["writable_files"].append(name)
        spec["acceptance"].append({"id": ac, "description": f"{module}.calculate(value) returns {operation}."})
        spec["tests"][0]["acceptance_ids"].append(ac)
    for args in (("init", "-q"), ("add", "."), ("-c", "user.name=Fixture", "-c",
                 "user.email=fixture@localhost", "commit", "-qm", "Fixture")):
        subprocess.run(["git", *args], cwd=root, check=True)
    return spec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    config = args.config.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="gcode-workflow-smoke-") as directory:
        root = Path(directory)
        repo = root / "project"
        spec = fixture(repo, args.workers)
        spec_path = root / "spec.yaml"
        spec_path.write_text(yaml.safe_dump(spec))
        home = root / "home"
        home.mkdir()
        result = subprocess.run(
            [sys.executable, "-m", "gcode", "workflow", "start", "--spec", str(spec_path),
             "--config", str(config), "--mode", "dontAsk", "--max-total-tokens", "120000"],
            cwd=repo, env={**os.environ, "HOME": str(home)}, capture_output=True, text=True,
            timeout=420,
        )
        row = json.loads(result.stdout) if result.stdout else {}
        if row.get("id"):
            status = subprocess.run(
                [sys.executable, "-m", "gcode", "workflow", "status", row["id"], "--events"],
                cwd=repo, capture_output=True, text=True, check=True, timeout=20,
            )
            row = json.loads(status.stdout)
        row["fixture_sha256"] = hashlib.sha256(spec_path.read_bytes()).hexdigest()
        row["exit_code"] = result.returncode
        row["progress"] = result.stderr if row.get("id") else "CLI produced no workflow record"
        if row.get("delivery"):
            row["diff_text"] = subprocess.check_output(
                ["git", "show", "--format=", row["delivery"]["commit"]], cwd=repo, text=True
            )
        if row.get("final_tests"):
            artifacts = ArtifactStore(repo / ".gcode/runtime/artifacts")
            row["final_test_logs"] = {
                receipt["id"]: artifacts.get(receipt["log"]).decode() for receipt in row["final_tests"]
            }
        args.output.write_text(json.dumps(row, ensure_ascii=False, indent=2))
        print(json.dumps({k: row[k] for k in ("stage", "reason", "exit_code") if k in row}))
        return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
