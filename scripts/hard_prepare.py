"""Rebuild the frozen benchmark from local LiveCodeBench JSONL shards."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import pickletools
import zlib

from scripts.hard_judge import MANIFEST

MAX_DECODED = 512 * 1024**2


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _private(raw):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    decoder = zlib.decompressobj()
    blob = decoder.decompress(base64.b64decode(raw, validate=True), MAX_DECODED + 1)
    if len(blob) > MAX_DECODED or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid or oversized test archive")
    # Inspect the envelope as data. Never ask pickle to construct Python objects.
    text = None
    for op, arg, pos in pickletools.genops(blob):
        if op.name in {"BINUNICODE", "SHORT_BINUNICODE", "BINUNICODE8"} and text is None:
            text = arg
        elif op.name == "STOP" and pos == len(blob) - 1 and text is not None:
            return json.loads(text)
        elif op.name not in {"PROTO", "FRAME", "MEMOIZE", "BINPUT", "LONG_BINPUT"}:
            raise ValueError("unsupported archive opcode")
    raise ValueError("incomplete test archive")


def _case(row, task):
    tests = []
    for split, source in (("public", json.loads(row["public_test_cases"])),
                          ("private", _private(row["private_test_cases"]))):
        group = [{k: t[k] for k in ("input", "output", "testtype")} for t in source]
        if (len(group) != task[split + "Tests"]
                or hashlib.sha256(_encode(group)).hexdigest() != task[split + "TestsSha256"]):
            raise ValueError(f"{task['id']}: {split} tests mismatch")
        tests.extend(group)
    meta = row["metadata"]
    if isinstance(meta, str):
        meta = json.loads(meta)
    statement = row["question_content"]
    if hashlib.sha256(statement.encode()).hexdigest() != task["statementSha256"]:
        raise ValueError(f"{task['id']}: statement mismatch")
    case = _encode(dict(id=task["id"], title=row["question_title"], platform=row["platform"],
                        timeLimit=6, statement=statement, starter=row.get("starter_code") or "",
                        fnName=meta.get("func_name"), publicTestCount=task["publicTests"],
                        tests=tests))
    if hashlib.sha256(case).hexdigest() != task["caseSha256"]:
        raise ValueError(f"{task['id']}: case mismatch")
    return case


def prepare(source: Path, output: Path, *, pilot_only: bool = False):
    if output.exists() or output.is_symlink():
        raise FileExistsError("choose a new output directory")
    manifest = json.loads(MANIFEST.read_bytes())
    splits = ("pilot",) if pilot_only else ("formal", "pilot")
    tasks = [t for t in manifest["tasks"] if t["split"] in splits]
    cases = {}
    for name in sorted({t["sourceFile"] for t in tasks}):
        wanted = {t["id"]: t for t in tasks if t["sourceFile"] == name}
        with (source / name).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != manifest["sourceFiles"][name]:
                raise ValueError(f"{name}: shard mismatch")
            stream.seek(0)
            for line in stream:
                row = json.loads(line)
                key = f"{row['platform']}-{row['question_id']}"
                if key in wanted:
                    cases[key] = _case(row, wanted.pop(key))
                    if not wanted:
                        break
        if wanted:
            raise ValueError(f"{name}: missing tasks {sorted(wanted)}")

    # Validate everything before creating the target. mkdir refuses an existing
    # directory even if another preparation finished while reading the shards.
    output.mkdir(mode=0o700)
    (output / "cases").mkdir(mode=0o700)
    for key, raw in cases.items():
        (output / "cases" / (key + ".json")).write_bytes(raw)
    for split in splits:
        keys = [t["id"] for t in tasks if t["split"] == split]
        (output / (split + ".json")).write_bytes(_encode(keys))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="local JSONL directory")
    parser.add_argument("--output", type=Path, required=True, help="new benchmark directory")
    parser.add_argument("--pilot-only", action="store_true", help="only build calibration tasks")
    args = parser.parse_args()
    prepare(args.source, args.output, pilot_only=args.pilot_only)
