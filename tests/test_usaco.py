from argparse import Namespace
import hashlib
import json
import sys

import pytest

from scripts import hard_judge as judge
from scripts.hard_progress import Trial
from scripts.hard_worker import FORMAL
from scripts.rebuild_usaco import statement


def test_selection():
    manifest = json.loads(judge.USACO_MANIFEST.read_bytes())
    rows = manifest["tasks"]
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(rows) == 30
    assert ids[-1] == "usaco-1333" and "usaco-1478" not in ids
    lengths = manifest["excluded"]["minimalBytesOverOutputLimit"]
    assert len(lengths) == 5 and min(lengths.values()) > judge.MAX_OUT
    assert sum(r["publicTests"] for r in rows) == 72
    assert sum(r["privateTests"] for r in rows) == 538
    assert max(r["maxOutputBytes"] for r in rows) < judge.MAX_OUT


def test_formula_and_sample_markup():
    text, examples = statement(
        """<span id="probtext-text" class="mathjax"><p>$a<b$ and $c>d$ or $x &lt; y$.
        <pre class='in'>1</pre><pre class='out'>2</pre></span>"""
    )
    assert "$a<b$ and $c>d$ or $x < y$." in text
    assert examples == [dict(input="1\n", output="2\n", testtype="stdin")]


def test_usaco_order_and_formal_settings(tmp_path, monkeypatch):
    (tmp_path / "cases").mkdir()
    ids = ["usaco-1", "usaco-2"]
    rows = []
    for key in ids:
        case = dict(id=key, title="Count", statement="Count tokens", timeLimit=6,
                    publicTestCount=1, tests=[dict(input="7", output="1"),
                                              dict(input="0 2", output="2")])
        raw = json.dumps(case).encode()
        (tmp_path / "cases" / (key + ".json")).write_bytes(raw)
        rows.append(dict(id=key, caseSha256=hashlib.sha256(raw).hexdigest()))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"tasks": rows}))
    monkeypatch.setattr(judge, "USACO_MANIFEST", manifest)
    order = tmp_path / "formal.json"
    order.write_text(json.dumps(ids))
    args = Namespace(split="formal", data=tmp_path, out=tmp_path / "results")
    trial = Trial(args, judge, None, mode="fixture")
    assert trial.limits == FORMAL and trial.parallel_batches == 2
    assert json.loads((trial.root / "manifest.json").read_bytes())["protocol"] == "usaco-progress-v2"
    assert trial.cases["001"]["public"] == [dict(input="7", output="1")]
    assert judge._accept(ids[0], "", "1 2", "1\n 2") and not judge._accept(ids[0], "", "1", "2")
    order.write_text(json.dumps(ids[::-1]))
    with pytest.raises(ValueError, match="order"):
        judge.public_case(tmp_path, ids[0])


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
def test_maximum_io(tmp_path):
    rows = json.loads(judge.USACO_MANIFEST.read_bytes())["tasks"]
    size = max(r["maxInputBytes"] for r in rows)
    target = max(r["maxOutputBytes"] for r in rows)
    program = (f"import sys; assert len(sys.stdin.buffer.read()) == {size}; "
               f"sys.stdout.buffer.write(b'0' * {target})")
    status, output = judge._run(tmp_path, program, "1" * size)
    assert status == "pass" and len(output) == target
