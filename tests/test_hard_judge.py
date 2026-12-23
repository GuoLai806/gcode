import hashlib
import json
import sys

import pytest

from scripts import hard_judge as judge

mac = pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    def example(x, y):
        return {"input": x, "output": y, "testtype": "stdin"}

    case = dict(id="demo", timeLimit=6, title="Double", statement="Double the input.",
                publicTestCount=1, tests=[example("2\n", "4\n"), example(" 2 ", "4"),
                                          example("913\n", "1826"), example("-1", "-2")])
    raw = json.dumps(case).encode()
    (tmp_path / "cases").mkdir()
    (tmp_path / "cases/demo.json").write_bytes(raw)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"tasks": [{"id": "demo",
                                "caseSha256": hashlib.sha256(raw).hexdigest()}]}))
    monkeypatch.setattr(judge, "MANIFEST", manifest)
    return tmp_path


def test_frozen_selection():
    tasks = json.loads(judge.MANIFEST.read_bytes())["tasks"]
    assert len({t["id"] for t in tasks}) == len(tasks) == 36
    assert [t["rank"] for t in tasks[:30]] == [1 + (2*i+1)*50//60 for i in range(30)]
    assert [t["rank"] for t in tasks[30:]] == [4, 14, 22, 29, 2, 47]
    for t in tasks:
        assert t["privateTests"] > len(t["excludedPrivateIndices"])


def test_alternative_outputs():
    triple = "atcoder-arc185_c"
    inp = "4 6\n1 2 3 3"
    assert judge._accept(triple, inp, "1 2 3", "1 2 4")
    for bad in ("-1", "1 2 2", "1 2 5", "2 1 3", "1 3 4", "1 2 4 4"):
        assert not judge._accept(triple, inp, "1 2 3", bad)
    parity = "atcoder-arc188_c"
    inp = "3 2\n1 2 0\n2 1 0"
    assert judge._accept(parity, inp, "000", "111")
    for bad in ("-1", "1101", "100", "22", "01x"):
        assert not judge._accept(parity, inp, "000", bad)
    impossible = "4 4\n1 3 0\n1 4 1\n2 3 0\n2 4 0"
    assert judge._accept(parity, impossible, "-1", "-1")
    assert not judge._accept(parity, impossible, "-1", "0000")


def test_integrity_failure(setup):
    assert judge.public_case(setup, "demo")["public"] == [{"input": "2\n", "output": "4\n"}]
    (setup / "cases/demo.json").write_bytes(b"{}")
    result = judge.grade(setup, "demo", "pass")
    assert result["status"] == "infra_error" and result["checked"] == 0


@mac
def test_grade_and_redaction(setup):
    good = "import sys; print(2*int(sys.stdin.buffer.readline()))"
    assert judge.grade(setup, "demo", good)["passed"]
    result = judge.grade(setup, "demo", good, private=True)
    assert result["passed"] and result["checked"] == result["total"] == 2
    bad = judge.grade(setup, "demo", "print(input())", private=True)
    assert bad["status"] == "wrong_answer" and bad["checked"] == 1
    assert "913" not in bad["detail"] and "1826" not in bad["detail"]
    assert judge.grade(setup, "demo", "raise ValueError")["status"] == "runtime_error"


@mac
def test_sandbox_denies_host_access(setup, monkeypatch):
    monkeypatch.setenv("FAKE_CREDENTIAL", "demo")
    blocked = setup / "blocked"
    source = f"""
import os, socket, errno
assert 'FAKE_CREDENTIAL' not in os.environ
for op in (lambda: open({str(setup / "manifest.json")!r}),
           lambda: open({str(blocked)!r}, 'w'), os.fork):
    try:
        op()
    except PermissionError:
        continue
    raise AssertionError()
assert socket.socket().connect_ex(('127.0.0.1', 1)) in (errno.EPERM, errno.EACCES)
print(4)
"""
    assert judge.grade(setup, "demo", source)["passed"]
    assert not blocked.exists()


@mac
def test_termination_and_recovery(setup, monkeypatch):
    monkeypatch.setattr(judge, "MAX_OUT", 1024)
    monkeypatch.setattr(judge, "MAX_RSS", 64 * 1024**2)
    assert judge._run(setup, "print('x'*10000)", "")[0] == "output_limit"
    assert judge._run(setup, "import time; b=bytearray(96*1024**2); time.sleep(1)", "")[0] == "memory_limit"
    monkeypatch.setattr(judge, "LIMIT", 0.5)
    assert judge._run(setup, "while True: pass", "")[0] == "timeout"
    assert judge._run(setup, "print(42)", "") == ("pass", "42\n")


def test_missing_task_info_requires_confirmed_exit():
    import errno
    import subprocess
    import time
    from unittest.mock import Mock

    deadline = time.monotonic() + 6
    process = Mock()
    process.poll.return_value = None
    assert not judge._confirmed_exit(process, errno.EPERM, deadline)
    process.wait.assert_not_called()

    process.wait.side_effect = subprocess.TimeoutExpired("sandbox", .01)
    assert not judge._confirmed_exit(process, errno.ESRCH, deadline)
    process.wait.assert_called_once_with(timeout=.01)

    process.wait.side_effect = None
    process.wait.return_value = 0
    assert judge._confirmed_exit(process, errno.ESRCH, deadline)
    assert judge._confirmed_exit(process, errno.ESRCH, time.monotonic() - 1)
    process.wait.assert_called_with(timeout=0)


@mac
@pytest.mark.parametrize("code,status", [("print(42)", "pass"), ("raise ValueError", "runtime_error")])
def test_exit_race_preserves_output_and_exit_code(setup, monkeypatch, code, status):
    import errno
    import time
    from unittest.mock import Mock

    library = Mock()

    def missing(*args):
        time.sleep(.06)  # permit the short program to exit before the monitor reads it
        judge.ctypes.set_errno(errno.ESRCH)
        return 0

    library.proc_pidinfo.side_effect = missing
    monkeypatch.setattr(judge.ctypes, "CDLL", lambda *a, **kw: library)
    result, text = judge._run(setup, code, "")
    assert library.proc_pidinfo.called
    assert result == status
    assert text == ("42\n" if status == "pass" else "")
