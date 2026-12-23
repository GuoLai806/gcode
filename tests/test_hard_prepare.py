import base64
import hashlib
import json
import zlib

import pytest

from scripts import hard_prepare as prep


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def packed(blob):
    return base64.b64encode(zlib.compress(blob)).decode()


@pytest.fixture
def shards(tmp_path, monkeypatch):
    manifest = {"tasks": [], "sourceFiles": {}}
    for split, name in [("pilot", "test4.jsonl"), ("formal", "test.jsonl")]:
        public = [{"input": "1", "output": "2", "testtype": "stdin"}]
        private = [{"input": "4", "output": "5", "testtype": "stdin"}]
        payload = prep._encode(private)
        envelope = b"\x80\x04\x8c" + bytes([len(payload)]) + payload + b"\x94."
        row = dict(platform="atcoder", question_id=split, question_title="Test",
                   question_content="Add 1", metadata="{}", public_test_cases=json.dumps(public),
                   private_test_cases=packed(envelope) if split == "formal" else payload.decode())
        raw = json.dumps(row).encode() + b"\n"
        (tmp_path / name).write_bytes(raw)
        manifest["sourceFiles"][name] = sha(raw)
        key = "atcoder-" + split
        case = dict(id=key, platform="atcoder", title="Test", statement="Add 1", fnName=None,
                    publicTestCount=1, starter="", timeLimit=6, tests=public + private)
        manifest["tasks"].append(dict(
            id=key, split=split, sourceFile=name, publicTests=1, privateTests=1,
            publicTestsSha256=sha(prep._encode(public)), privateTestsSha256=sha(payload),
            statementSha256=sha(b"Add 1"), caseSha256=sha(prep._encode(case))))
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(prep, "MANIFEST", path)
    return tmp_path


def test_both_splits_and_no_overwrite(shards):
    output = shards / "out"
    prep.prepare(shards, output)
    for split in ["formal", "pilot"]:
        key, = json.loads((output / (split + ".json")).read_bytes())
        assert key == "atcoder-" + split
        case = json.loads((output / "cases" / (key + ".json")).read_bytes())
        assert case["publicTestCount"] == 1 and [t["output"] for t in case["tests"]] == ["2", "5"]
    with pytest.raises(FileExistsError):
        prep.prepare(shards, output)
    assert (output / "formal.json").exists()


def test_wrong_shard_and_pilot_subset(shards):
    (shards / "test.jsonl").write_bytes(b"invalid")
    output = shards / "out"
    with pytest.raises(ValueError, match="shard mismatch"):
        prep.prepare(shards, output)
    assert not output.exists()
    prep.prepare(shards, output, pilot_only=True)
    assert (output / "pilot.json").exists() and not (output / "formal.json").exists()


@pytest.mark.parametrize("field", ["caseSha256", "statementSha256", "publicTestsSha256", "privateTestsSha256"])
def test_per_task_integrity(shards, field):
    manifest = json.loads(prep.MANIFEST.read_bytes())
    manifest["tasks"][0][field] = "wrong"
    prep.MANIFEST.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="mismatch"):
        prep.prepare(shards, shards / "out")
    assert not (shards / "out").exists()


def test_rejects_object_opcodes_trailing_bytes_and_large_data(monkeypatch):
    with pytest.raises(ValueError, match="opcode"):
        prep._private(packed(b"cbuiltins\nlist\n."))
    with pytest.raises(ValueError):
        prep._private(packed(b"\x8c\x02[].trailing"))
    monkeypatch.setattr(prep, "MAX_DECODED", 32)
    with pytest.raises(ValueError, match="oversized"):
        prep._private(packed(b"x" * 100))
