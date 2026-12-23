"""Materialize the pre-registered grid variant locally, without displaying any grids."""

import argparse
import hashlib
import json
from pathlib import Path
import zipfile

from scripts.hard_judge import GRID_MANIFEST


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def rank(stem):
    return sha(("gcode-issue3-arc-v1/" + stem).encode())


def grid(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30 or not isinstance(rows[0], list):
        raise ValueError("Invalid dimensions")
    width = len(rows[0])
    if not 1 <= width <= 30 or not all(
        isinstance(row, list) and len(row) == width and
        all(type(cell) is int and 0 <= cell <= 9 for cell in row) for row in rows
    ):
        raise ValueError("Invalid grid")
    return f"{len(rows)} {width}\n" + "".join(" ".join(map(str, row)) + "\n" for row in rows)


def parse(raw):
    source = json.loads(raw)
    if set(source) != {"train", "test"}:
        raise ValueError("Invalid task")
    groups = []
    for name in ("train", "test"):
        pairs = source[name]
        if not isinstance(pairs, list) or not pairs or not all(set(p) == {"input", "output"} for p in pairs):
            raise ValueError("Invalid pairs")
        groups.append([dict(input=grid(p["input"]), output=grid(p["output"]), testtype="stdin")
                       for p in pairs])
    return groups


def rebuild(archive, target):
    config = json.loads(GRID_MANIFEST.read_bytes())
    if sha(archive.read_bytes()) != config["archiveSha256"]:
        raise ValueError("Archive differs from the registered snapshot")
    prefix = "ARC-AGI-2-" + config["revision"] + "/"
    rows = config["tasks"]
    with zipfile.ZipFile(archive) as z:
        def files(split):
            return [name for name in z.namelist()
                    if name.startswith(prefix + "data/" + split + "/") and name.endswith(".json")]

        training = files("training")
        ordered = sorted(files("evaluation"), key=lambda p: (rank(Path(p).stem), Path(p).stem))
        if len(training) != 1000 or len(ordered) != 120 or len(set(ordered)) != 120 or len(rows) != 30:
            raise ValueError("Unexpected population")
        for path in training:
            parse(z.read(path))  # format validation only

        cases, seen = {}, set()
        for i, path in enumerate(ordered):
            raw = z.read(path)
            demos, targets = parse(raw)
            for pair in demos + targets:
                fingerprint = sha(pair["input"].encode())
                if fingerprint in seen:
                    raise ValueError("Repeated input in frozen evaluation pool; inspect before use")
                seen.add(fingerprint)
            if i >= len(rows):
                continue
            entry = rows[i]
            key = f"grid-{i + 1:03}"
            data = encode(dict(id=key, title="Grid transformation", platform="grid",
                               statement=config["statement"], starter="", fnName=None,
                               timeLimit=6, publicTestCount=len(demos), tests=demos + targets))
            if (entry["id"] != key or rank(Path(path).stem) != entry["orderSha256"]
                    or sha(raw) != entry["sourceSha256"] or sha(data) != entry["caseSha256"]
                    or sha(encode(demos)) != entry["publicTestsSha256"]
                    or len(demos) != entry["publicTests"] or len(targets) != entry["privateTests"]):
                raise ValueError(f"Frozen membership or content mismatch at {key}")
            cases[key] = data
        license_text = z.read(prefix + "LICENSE")

    target.mkdir(mode=0o700)
    (target / "cases").mkdir(mode=0o700)
    for key, data in cases.items():
        (target / "cases" / (key + ".json")).write_bytes(data)
    (target / "formal.json").write_bytes(encode(list(cases)))
    (target / "LICENSE").write_bytes(license_text)
    print("Selected", len(cases), "public", sum(t["publicTests"] for t in rows),
          "held out", sum(t["privateTests"] for t in rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    rebuild(args.archive, args.destination)
