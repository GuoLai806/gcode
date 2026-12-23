from argparse import Namespace
import asyncio
import json

import pytest

from scripts.hard_progress import Trial, read


class Fixture:
    def __init__(self, root):
        self.args = Namespace(data=root, out=root / "results", split="pilot")
        (root / "pilot.json").write_text(json.dumps(["one", "two", "three"]))
        self.solves, self.active, self.maximum = [], 0, 0
        self.hidden = []

    def public_case(self, data, key):
        return dict(id=key, title=key, statement="problem", public=[{"input": "1", "output": "2"}])

    async def solve(self, case, work, *, prior, feedback):
        assert not list(work.iterdir())
        self.solves.append((case["id"], feedback))
        self.active += 1
        self.maximum = max(self.active, self.maximum)
        await asyncio.sleep(0)
        self.active -= 1
        return dict(status="ok", summary="done", source=case["id"] + feedback, seconds=1,
                    calls=[], tools=[], tokens=10)

    def grade(self, data, key, source, *, private):
        if private:
            self.hidden.append((key, source))
        return dict(status="ok", passed=True, checked=1, total=1, seconds=1, detail="")

    def run(self, stage, arm=None):
        trial = Trial(self.args, self, self, mode="fixture")
        asyncio.run(trial.run(stage, arm))
        return trial.root


def test_initial_resume_and_interruption(tmp_path):
    fake = Fixture(tmp_path)
    root = fake.run("initial")
    assert fake.maximum == 3 and not fake.hidden
    assert read(root / "shared/001/solve/result.json")["source"] == "one"
    fake.run("initial")
    assert len(fake.solves) == 3
    (root / "shared/001/solve/result.json").unlink()
    with pytest.raises(RuntimeError, match="Pending or unknown"):
        fake.run("initial")
    assert len(fake.solves) == 3
