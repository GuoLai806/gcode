"""Rebuild frozen cases from local USACO pages and ZIPs. No network or extraction."""

import argparse
import hashlib
import html
import json
from pathlib import Path
import re
import zipfile

from scripts.hard_judge import USACO_MANIFEST, MAX_OUT


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def checked(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Changed source: {path.name}")
    return data


def statement(page):
    body = page.split('<span id="probtext-text" class="mathjax">', 1)[1].split('</span>', 1)[0]
    body = re.sub(r"<figure>.*?</figure>",
                  "[Supplementary diagram omitted; its description is above.]", body, flags=re.S)
    # Match only the observed markup. In particular, never erase comparisons between < and >.
    text = body.replace("<li>", "\n- ")
    text = re.sub(r"</?(?:div|p|h4|pre|ul|ol|br)(?: class='[^']*')?>", "\n", text)
    text = html.unescape(re.sub(r"</?strong>|</li>", "", text))
    text = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", text).strip()
    examples = []
    for kind, block in re.findall(r"<pre class='(in|out)'>(.*?)</pre>", body, re.S):
        sample = html.unescape(block).strip("\n") + "\n"
        if kind != ("out" if len(examples) % 2 else "in") or sample.strip() not in text:
            raise ValueError("Missing or unordered sample")
        examples.append(sample)
    if not examples or len(examples) % 2:
        raise ValueError("Incomplete samples")
    return text, [pair(i, o) for i, o in zip(examples[::2], examples[1::2])]


def pair(stdin, stdout):
    return {"input": stdin, "output": stdout, "testtype": "stdin"}


def archive(root, entry):
    path = root / Path(entry["data"]).name
    checked(path, entry["zipSha256"])
    with zipfile.ZipFile(path) as z:
        numbers = sorted(int(n[:-3]) for n in z.namelist() if re.fullmatch(r"\d+\.in", n))
        for idx in numbers:
            yield idx, pair(*(
                z.read(f"{idx}.{ext}").decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                for ext in ("in", "out")
            ))


def normalized(value):
    return " ".join(value.split())


def rebuild(root, target):
    manifest = json.loads(USACO_MANIFEST.read_bytes())
    skipped = manifest["excluded"]
    lengths = {}
    for index, test in archive(root, skipped):
        length = len(normalized(test["output"]).encode())
        if length > MAX_OUT:
            lengths[str(index)] = length
    if lengths != skipped["minimalBytesOverOutputLimit"]:
        raise ValueError("Output limit evidence changed")

    target.mkdir(mode=0o700)
    cases = target / "cases"
    cases.mkdir(mode=0o700)
    keys = []
    for row in manifest["tasks"]:
        key = row["id"]
        page = checked(root / (key.removeprefix("usaco-") + ".html"), row["htmlSha256"])
        text, public = statement(page.decode())
        expected = {normalized(x["input"]): normalized(x["output"]) for x in public}
        tests = list(public)
        for _, test in archive(root, row):
            value = normalized(test["input"])
            if value in expected:
                if expected[value] != normalized(test["output"]):
                    raise ValueError(f"{key}: contradictory sample")
            else:
                tests.append(test)
        case = dict(id=key, title=row["title"], platform="usaco", timeLimit=6,
                    statement=text, starter="", fnName=None, publicTestCount=len(public), tests=tests)
        raw = encode(case)
        if hashlib.sha256(raw).hexdigest() != row["caseSha256"]:
            raise ValueError(f"{key}: fixture mismatch")
        (cases / (key + ".json")).write_bytes(raw)
        keys.append(key)
        print(key, len(public), len(tests) - len(public), flush=True)
    (target / "formal.json").write_bytes(encode(keys))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    rebuild(args.source, args.destination)
