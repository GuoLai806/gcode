import hashlib
import json
import sys

import pytest

from scripts import hard_judge as judge
from scripts.hard_progress import main
from scripts import hard_worker
from scripts.rebuild_grid import encode, grid


def test_manifest_and_grid_format():
    rows = json.loads(judge.GRID_MANIFEST.read_bytes())["tasks"]
    assert [t["id"] for t in rows] == [f"grid-{i:03}" for i in range(1, 31)]
    assert [t["orderSha256"] for t in rows] == sorted(t["orderSha256"] for t in rows)
    assert sum(t["publicTests"] for t in rows) == 90
    assert sum(t["privateTests"] for t in rows) == 41
    assert grid([[0, 9], [2, 4]]) == "2 2\n0 9\n2 4\n"
    for invalid in ([], [[]], [[0], [2, 3]], [[False]], [[10]], [[0] * 31]):
        with pytest.raises(ValueError):
            grid(invalid)


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
def test_grid_cli_isolation(tmp_path, monkeypatch):
    key = "grid-001"
    example = {"input": grid([[1]]), "output": grid([[2]])}
    secret = {"input": grid([[8, 6]]), "output": grid([[5]])}
    case = dict(id=key, title="Grid transformation", statement="Synthetic",
                timeLimit=6, publicTestCount=1, tests=[example, secret])
    (tmp_path / "cases").mkdir()
    (tmp_path / "cases" / (key + ".json")).write_bytes(encode(case))
    file = tmp_path / "grid.json"
    file.write_bytes(encode({"tasks": [dict(id=key, caseSha256=hashlib.sha256(encode(case)).hexdigest())]}))
    monkeypatch.setattr(judge, "GRID_MANIFEST", file)
    order = tmp_path / "formal.json"
    order.write_bytes(encode([key]))

    async def fake(public, work, *, prior, feedback, limits):
        assert public == dict(id=key, title=case["title"], statement="Synthetic", public=[example])
        assert limits == hard_worker.FORMAL
        return dict(status="ok", source="print('1 1 2')", calls=[], tokens=0)

    monkeypatch.setattr(hard_worker, "solve", fake)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["hard_progress", "--split", "formal", "--data",
                                      str(tmp_path), "--out", str(out), "--stage", "initial"])
    main()
    manifest = json.loads((out / "formal/manifest.json").read_bytes())
    assert manifest["protocol"] == "grid-progress-v2" and manifest["max_concurrent"] == 6
    assert json.loads((out / "formal/shared/001/samples/result.json").read_bytes())["passed"]
    result = judge.grade(tmp_path, key, "print('1 1 2')", private=True)
    assert result["status"] == "wrong_answer" and "got=" not in result["detail"]
    assert judge.grade(tmp_path, key, "print('1 1 5')", private=True)["passed"]
    order.write_text("[]")
    with pytest.raises(ValueError, match="order"):
        judge.public_case(tmp_path, key)
