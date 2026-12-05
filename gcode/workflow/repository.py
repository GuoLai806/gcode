from __future__ import annotations

import fcntl
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

from gcode.worktree import WorktreeManager


class WorkflowBlocked(RuntimeError):
    pass


class Repository:
    def __init__(self, root: Path, runtime: Path):
        self.root = root
        self.runtime = runtime
        self.manager = WorktreeManager(
            str(root), worktree_dir=str(runtime / "worktrees"), inherit_local_setup=False
        )

    def git(self, *args, cwd=None, ok=(0,)):
        env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "LANG") if key in os.environ}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", LC_ALL="C")
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=GCode Harness", "-c", "user.email=gcode@localhost", *args],
            cwd=cwd or self.root, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="surrogateescape", env=env, timeout=30,
        )
        if result.returncode not in ok:
            raise WorkflowBlocked(f"Git {args[0]} failed: {result.stderr.strip()[:500]}")
        return result.stdout

    @contextmanager
    def lock(self):
        self.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.runtime / "workflow.lock").open("a") as stream:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkflowBlocked("a workflow is already executing in this checkout") from exc
            yield

    def clean_source(self, base=None):
        entries = self.status(self.root)
        if any(not path.startswith(".gcode/") for path in entries):
            raise WorkflowBlocked("source checkout has local changes; they were left in place")
        # An untracked local manifest is normally in .gcode, never a tracked change.
        if self.git("diff", "--quiet", "HEAD", ok=(0, 1)) or self.git(
            "diff", "--name-only", "HEAD"
        ):
            raise WorkflowBlocked("source checkout has tracked local changes")
        current = self.head(self.root)
        if base is not None and base != current:
            raise WorkflowBlocked("source checkout moved since the workflow started")
        return current

    def head(self, path):
        return self.git("rev-parse", "--verify", "HEAD^{commit}", cwd=path).strip()

    def tree(self, commit, path=None):
        return self.git("rev-parse", "--verify", f"{commit}^{{tree}}", cwd=path).strip()

    def status(self, path, *, ignored=False):
        args = ["status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all"]
        if ignored:
            args.append("--ignored=matching")
        return [entry[3:] for entry in self.git(*args, cwd=path).split("\0") if entry]

    def clean_candidate(self, path, commit):
        if self.head(path) != commit or self.status(path, ignored=True):
            raise WorkflowBlocked("candidate checkout is dirty or has moved")

    def check_test_paths(self, base, tests):
        for test in tests:
            entries = self.git("ls-tree", "-r", base, "--", test.path).splitlines()
            if not entries or any(not entry.startswith("100") for entry in entries):
                raise WorkflowBlocked(f"test path must contain tracked regular files: {test.path}")
            if test.runner == "unittest" and not any(
                Path(entry.split("\t", 1)[-1]).match("test*.py") for entry in entries
            ):
                raise WorkflowBlocked(f"unittest needs a directory with tracked test*.py: {test.path}")

    async def workspace(self, name, base):
        wt = await self.manager.create(name, base)
        path = Path(wt.path)
        self.clean_candidate(path, base)
        return path

    def diff(self, first, second, path=None):
        return self.git("diff", "--no-ext-diff", "--no-textconv", first, second, cwd=path)

    def changed(self, base, head):
        return set(self.git("diff", "--name-only", "--no-renames", "-z", base, head).split("\0")) - {""}

    def commit_edits(self, path, base, files, title):
        if self.head(path) != base:
            raise WorkflowBlocked("worker checkout HEAD changed outside the harness")
        changed = set(self.status(path, ignored=True))
        if not changed <= set(files):
            raise WorkflowBlocked("worker modified an undeclared file")
        if not changed:
            return base, None
        for name in changed:
            target = path / name
            if target.resolve() != target or (target.exists() and not target.is_file()):
                raise WorkflowBlocked("only regular files in the worktree can be committed")
        self.git("add", "-f", "-A", "--", *sorted(changed), cwd=path)
        self.git("commit", "-m", title, cwd=path)
        head = self.head(path)
        self.clean_candidate(path, head)
        if not self.changed(base, head) <= set(files):
            raise WorkflowBlocked("committed diff is outside the worker scope")
        return head, head

    def apply(self, path, candidates):
        for candidate in candidates:
            if candidate:
                self.git("cherry-pick", "--keep-redundant-commits", candidate, cwd=path)
        head = self.head(path)
        self.clean_candidate(path, head)
        return head

    def describe(self, path, commit):
        return {"workspace": str(path), "commit": commit, "tree": self.tree(commit, path),
                "branch": self.git("symbolic-ref", "--short", "HEAD", cwd=path).strip()}

    def verify(self, candidate):
        path = Path(candidate["workspace"])
        if (not path.is_relative_to(self.runtime / "worktrees")
                or path.resolve() != path or not path.is_dir()):
            raise WorkflowBlocked("candidate worktree is missing or no longer registered at its path")
        self.clean_candidate(path, candidate["commit"])
        if self.describe(path, candidate["commit"]) != candidate:
            raise WorkflowBlocked("candidate Git identity changed")
