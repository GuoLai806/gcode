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


class Paired(Fixture):
    def __init__(self, root):
        super().__init__(root)
        self.prompts = []

    async def ask(self, system, payload, *, max_tokens):
        from scripts import hard_progress as hp

        assert "secret" not in json.dumps(payload)
        self.prompts.append(system)
        accept = dict(action="accept", evidence="bound")
        reject = dict(action="rework", evidence="fix")
        if system == hp.REVIEW:
            assert set(payload) == {"case", "source", "samples"}
            value = reject if payload["source"] in ("one", "two") else accept
        elif system == hp.REPORT:
            value = {t: {"ref": row["ref"], "next": "verify", "observed": "written"}
                     for t, row in payload["table"].items()}
        elif hp.READ in system:
            value = {"read": list(payload["tickets"])}
        elif system.startswith(hp.FINAL):
            value = payload["reviews"]
        else:
            assert "reviews" not in payload
            assert set(payload["segments"]) == set(payload["tickets"])
            value = dict.fromkeys(payload["tickets"], accept)
        return dict(status="ok", output=value, calls=[{"usage": {"total_tokens": 2}}],
                    seconds=1, tokens=2)

    def grade(self, data, key, source, *, private):
        record = super().grade(data, key, source, private=private)
        if private:
            record["detail"] = "secret"
            if source in ("one", "twofix"):
                record.update(status="wrong_answer", passed=False)
        else:
            record["detail"] = source
        return record


def test_paired_grading_and_costs(tmp_path):
    from scripts.hard_progress import REVIEW

    fake = Paired(tmp_path)
    root = fake.run("initial")
    summaries = []
    for arm in "ABC":
        with pytest.raises(FileNotFoundError):
            fake.run("score", arm)
        fake.run("arm", arm)
        if arm == "A":
            assert not fake.hidden
        before = (len(fake.solves), len(fake.prompts))
        fake.run("arm", arm)
        fake.run("score", arm)
        fake.run("score", arm)
        assert (len(fake.solves), len(fake.prompts)) == before
        scores = read(root / arm / "score.json")
        assert scores["tickets"]["001"]["fixed"]
        assert scores["tickets"]["002"]["regressed"]
        assert scores["tickets"]["001"]["attempts"][1]["public"]["detail"] == "onefix"
        summary = scores["summary"]
        assert summary["total"] == 3 and summary["code_pass"] == summary["delivered_pass"] == 2
        assert summary["public_pass_first"]["false_accept"] == 1
        assert summary["public_pass_after_review"]["false_reject"] == 1
        assert summary["fixed"] == summary["regressed"] == 1
        assert summary["seconds"] > 0
        summaries.append(summary)
    a, b, c = summaries
    assert a["tokens"] == b["tokens"] == 5 * 10 + 5 * 2 + 6 * 2
    assert c["tokens"] - a["tokens"] == c["report_tokens"] == 4
    assert c["invalid_reports"] == 0
    assert len(fake.solves) == 3 + 3 * 2
    assert fake.prompts.count(REVIEW) == len(fake.hidden) == 5
    assert read(root / "paired.json")["B_minus_A"]["001"]["delivered_delta"] == 0


def test_missing_decision_and_bad_reference(tmp_path):
    from scripts.hard_progress import REPORT, FINAL

    class Invalid(Paired):
        async def ask(self, system, payload, *, max_tokens):
            reply = await super().ask(system, payload, max_tokens=max_tokens)
            if system.startswith(FINAL):
                reply["output"]["003"] = {"action": "accept"}
            if system == REPORT and "003" in reply["output"]:
                reply["output"]["003"]["ref"] = "other"
            return reply

    fake = Invalid(tmp_path)
    root = fake.run("initial")
    fake.run("arm", "C")
    fake.run("score", "C")
    summary = read(root / "C/score.json")["summary"]
    assert summary["delivered_pass"] == 1 and summary["code_pass"] == 2
    assert summary["final"]["missing"] == summary["invalid_reports"] == 1


def test_account_failure_freezes_queue_and_retains_failure(tmp_path):
    class Account(Fixture):
        async def solve(self, case, work, *, prior, feedback):
            reply = await super().solve(case, work, prior=prior, feedback=feedback)
            if case["id"] == "one":
                reply.update(status="http_402", calls=[{"http": 402}], source="")
            return reply

    fake = Account(tmp_path)
    (tmp_path / "pilot.json").write_text(json.dumps(["one", "two", "three", "four"]))
    with pytest.raises(RuntimeError, match="Account unavailable"):
        fake.run("initial")
    assert len(fake.solves) == 3
    root = fake.run("initial")
    assert len(fake.solves) == 4 and fake.solves[-1][0] == "four"
    assert read(root / "shared/001/solve/result.json")["status"] == "http_402"
