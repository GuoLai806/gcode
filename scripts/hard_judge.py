"""Local macOS grader. Only the submitted Python program runs inside Seatbelt."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import tempfile
import time

MANIFEST = Path(__file__).resolve().parents[1] / "docs/development/issue-3-progress/hard/tasks.json"
USACO_MANIFEST = MANIFEST.with_name("usaco.json")
GRID_MANIFEST = MANIFEST.with_name("grid.json")
LIMIT = 6
MAX_OUT = 8 * 1024**2
MAX_RSS = 1024**3


def _case(data, key):
    selection = USACO_MANIFEST if key.startswith("usaco-") else MANIFEST
    if key.startswith("grid-"):
        selection = GRID_MANIFEST
    manifest = json.loads(selection.read_bytes())
    if selection != MANIFEST:
        if json.loads((data / "formal.json").read_bytes()) != [t["id"] for t in manifest["tasks"]]:
            raise ValueError("Frozen selection or order changed")
    entry = next(t for t in manifest["tasks"] if t["id"] == key)
    raw = (data / "cases" / (key + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["caseSha256"]:
        raise ValueError("fixture digest mismatch")
    case = json.loads(raw)
    if case["id"] != key or case["timeLimit"] != LIMIT:
        raise ValueError("invalid fixture")
    return case


def public_case(data: Path, key: str) -> dict:
    case = _case(data, key)
    return dict(id=key, title=case["title"], statement=case["statement"],
                public=[dict(input=t["input"], output=t["output"])
                        for t in case["tests"][:case["publicTestCount"]]])


def _accept(key, stdin, expected, actual):
    tokens = actual.split()
    if key not in ("atcoder-arc185_c", "atcoder-arc188_c") or tokens == ["-1"]:
        return tokens == expected.split()
    if key == "atcoder-arc185_c":
        if len(tokens) != 3 or not all(re.fullmatch(r"[0-9]{1,10}", t) for t in tokens):
            return False
        i, j, k = map(int, tokens)
        n, target, *a = map(int, stdin.split())
        return 1 <= i < j < k <= n and a[i-1] + a[j-1] + a[k-1] == target

    # Liar[a] XOR Liar[b] == testimony XOR confused[a].
    numbers = iter(map(int, stdin.split()))
    n, m = next(numbers), next(numbers)
    if len(tokens) != 1 or len(tokens[0]) != n or set(tokens[0]) - {"0", "1"}:
        return False
    graph = [[] for _ in range(n)]
    for _ in range(m):
        a, b, c = next(numbers)-1, next(numbers)-1, next(numbers)
        parity = c ^ int(tokens[0][a])
        graph[a].append((b, parity))
        graph[b].append((a, parity))
    color = [-1] * n
    for root in range(n):
        if color[root] != -1:
            continue
        color[root] = 0
        stack = [root]
        while stack:
            a = stack.pop()
            for b, parity in graph[a]:
                want = color[a] ^ parity
                if color[b] == -1:
                    color[b] = want
                    stack.append(b)
                elif color[b] != want:
                    return False
    return True


_BOOT = """
import os, resource, sys
resource.setrlimit(resource.RLIMIT_CORE, (0,0))
resource.setrlimit(resource.RLIMIT_CPU, (7,7))
source = os.read(0, int(sys.argv.pop()))
os.write(1,b'!')
exec(compile(source,'<submission>','exec'), {'__name__':'__main__'})
"""


def _confirmed_exit(proc, error, deadline):
    if proc.poll() is not None:
        return True
    if error != errno.ESRCH:
        return False
    # Darwin can remove PID task info just before waitpid reports the exit.
    # Wait at most one sampling interval and never extend the case deadline.
    try:
        proc.wait(timeout=min(.01, max(0, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        return False
    return True


def _run(data, source, stdin):
    if sys.platform != "darwin":
        raise OSError("macOS sandbox required")
    exe = str(Path(sys.executable).resolve())
    profile = f"""(version 1)(deny default)
        (allow process-exec (literal {json.dumps(exe)}))
        (allow sysctl-read)
        (allow file-read* (literal "/") (subpath "/System/Library") (subpath "/usr/lib")
            (subpath {json.dumps(str(Path(sys.base_prefix).resolve()))}))"""
    # Darwin's RLIMIT_AS cannot bound resident memory. Read PROC_PIDTASKINFO
    # in the parent, independent of the submission and its signal handlers.
    pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pidinfo
    info = (ctypes.c_uint64 * 12)()
    source = source.encode()
    with tempfile.NamedTemporaryFile(dir=data) as f:
        f.write(source + stdin.encode())
        f.flush()
        with open(f.name, "rb") as inp, selectors.DefaultSelector() as sel:
            proc = subprocess.Popen(
                ["/usr/bin/sandbox-exec", "-p", profile, exe, "-I", "-S", "-B",
                 "-c", _BOOT, str(len(source))],
                cwd="/", env={}, stdin=inp, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
            )
            try:
                sel.register(proc.stdout, selectors.EVENT_READ)
                output = bytearray()
                deadline = time.monotonic() + LIMIT
                while True:
                    if time.monotonic() > deadline:
                        return ("timeout" if output else "infra_error"), ""
                    if proc.poll() is None:
                        size = pidinfo(proc.pid, 4, 0, info, ctypes.sizeof(info))
                        if size != ctypes.sizeof(info):
                            if not _confirmed_exit(proc, ctypes.get_errno(), deadline):
                                return "infra_error", ""
                        elif info[1] > MAX_RSS:
                            return "memory_limit", ""
                    if sel.select(.01):
                        chunk = os.read(proc.stdout.fileno(), 65536)
                        if not chunk:
                            break
                        if not output:
                            deadline = time.monotonic() + LIMIT
                        output.extend(chunk)
                        if len(output) > MAX_OUT + 1:
                            return "output_limit", ""
                try:
                    code = proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    return ("timeout" if output else "infra_error"), ""
                if not output.startswith(b"!"):
                    return "infra_error", ""
                if code != 0:
                    return "runtime_error", ""
                return "pass", output[1:].decode(errors="replace")
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                proc.stdout.close()


def grade(data: Path, key: str, source: str, *, private: bool = False) -> dict:
    start = time.monotonic()
    checked = total = 0

    def done(status, detail=""):
        return dict(status=status, passed=status == "pass", checked=checked,
                    total=total, seconds=time.monotonic() - start, detail=detail)

    try:
        case = _case(data, key)
        n = case["publicTestCount"]
        tests = case["tests"][:n]
        if private:
            public_inputs = {" ".join(t["input"].split()) for t in tests}
            tests = [t for t in case["tests"][n:] if " ".join(t["input"].split()) not in public_inputs]
        total = len(tests)
        if not total:
            return done("infra_error", "empty split")
        for i, t in enumerate(tests, 1):
            status, actual = _run(data, source, t["input"])
            if status == "infra_error":
                return done(status, "sandbox unavailable")
            checked += 1
            if status == "pass" and not _accept(key, t["input"], t["output"], actual):
                status = "wrong_answer"
            if status != "pass":
                detail = f"case {i}: {status}"
                if not private:
                    detail += f"; input={t['input'][:400]!r}, expected={t['output'][:400]!r}, got={actual[:400]!r}"
                return done(status, detail)
        return done("pass")
    except Exception as exc:
        return done("infra_error", type(exc).__name__)
