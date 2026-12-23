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

    async def solve(self, case, work, *, prior, feedback, limits):
        assert (limits.solve_max_tokens, limits.solve_budget, limits.timeout, limits.max_turns) == (
            (65536, 262144, 1800, 4) if self.args.split == "formal" else (24576, 64000, 600, 4)
        )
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
    assert set(read(root / "manifest.json")) == {"protocol", "mode", "keys", "width", "cases"}
    assert read(root / "manifest.json")["protocol"] == "atcoder-progress-v1"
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

    async def ask(self, system, payload, *, max_tokens, timeout):
        from scripts import hard_progress as hp

        assert (max_tokens, timeout) == ((32768, 1800) if self.args.split == "formal" else (8192, 600))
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
        async def ask(self, system, payload, *, max_tokens, timeout):
            reply = await super().ask(system, payload, max_tokens=max_tokens, timeout=timeout)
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
        async def solve(self, case, work, *, prior, feedback, limits):
            reply = await super().solve(case, work, prior=prior, feedback=feedback, limits=limits)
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


def test_formal_waves_and_pairing(tmp_path, monkeypatch):
    from scripts.hard_progress import REVIEW, timing, review_pair

    class Waves(Paired):
        active_reviews = peak_reviews = 0

        async def ask(self, system, payload, *, max_tokens, timeout):
            if system == REVIEW:
                self.active_reviews += 1
                self.peak_reviews = max(self.peak_reviews, self.active_reviews)
                await asyncio.sleep(0.01)
                self.active_reviews -= 1
            return await super().ask(system, payload, max_tokens=max_tokens, timeout=timeout)

    fake = Waves(tmp_path)
    fake.args.split = "formal"
    keys = ["one", "two", "three", "four", "five", "six", "seven"]
    (tmp_path / "formal.json").write_text(json.dumps(keys))
    active = peak = 0
    grade = Trial.grade

    async def track(self, ticket, source, private=False, arm="shared"):
        nonlocal active, peak
        if private:
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0)
            active -= 1
        return await grade(self, ticket, source, private, arm)

    monkeypatch.setattr(Trial, "grade", track)
    root = fake.run("initial")
    assert fake.maximum == 6
    fake.run("arm", "B")
    assert fake.peak_reviews == 6
    frozen = read(root / "B/frozen.json")
    manifest = read(root / "manifest.json")
    assert manifest["protocol"] == "atcoder-progress-v2"
    assert manifest["limits"] == frozen["limits"] == dict(
        solve_max_tokens=65536, solve_budget=262144, ask_max_tokens=32768, timeout=1800, max_turns=4,
    )
    assert manifest["max_concurrent"] == 6 and manifest["score_max_sandboxes"] == 3
    assert frozen["parallel_batches"] == read(root / "manifest.json")["parallel_batches"] == 2
    assert [list(batch[0]["tickets"]) for batch in frozen["batches"]] == [
        ["001", "002", "003"], ["004", "005", "006"], ["007"],
    ]
    fake.run("score", "B")
    assert peak == 3
    sizes = len(fake.solves), len(fake.prompts), len(fake.hidden)
    for stage in ("initial", "arm", "score"):
        fake.run(stage, "B" if stage != "initial" else None)
    assert sizes == (len(fake.solves), len(fake.prompts), len(fake.hidden))
    stats = read(root / "B/score.json")["summary"]
    assert stats["tokens"] == 9 * 10 + (9 + 4 * 3) * 2
    assert stats["seconds"] > stats["timing"]["seconds"] > 0
    assert stats["review_pair"] == dict(valid=7, corrected=1, harmed=1, net=0, missing=0, no_truth=0)
    phases = [dict(initial=8, arm=1, score=2), dict(initial=3, arm=5, score=1),
              dict(initial=2, arm=3, score=4)]
    assert timing(phases, 1)["seconds"] == 29
    assert timing(phases, 2)["stages"] == dict(initial=10, arm=8, score=7)
    good = dict(initial="accept", review="rework", decision="rework", passed=False, hidden={"status": "wrong_answer"})
    assert review_pair([good, good | {"review": "missing"}, good | {"passed": None},
                        good | {"hidden": {"status": "no_source"}}]) == dict(
        valid=1, corrected=1, harmed=0, net=1, missing=1, no_truth=2,
    )


@pytest.mark.parametrize("failure", ["exception", "http_401"])
def test_formal_drains_inflight_and_stops_next_wave(tmp_path, failure):
    class Broken(Fixture):
        async def solve(self, case, work, *, prior, feedback, limits):
            reply = await super().solve(case, work, prior=prior, feedback=feedback, limits=limits)
            if case["id"] == "4":
                if failure == "exception":
                    raise ValueError("worker failed")
                reply.update(status=failure, calls=[{"http": 401}])
            else:
                await asyncio.sleep(0.01)
            return reply

    fake = Broken(tmp_path)
    fake.args.split = "formal"
    (tmp_path / "formal.json").write_text(json.dumps(list("1234567")))
    with pytest.raises((RuntimeError, ValueError)):
        fake.run("initial")
    shared = fake.args.out / "formal/shared"
    assert len(fake.solves) == 6 and not (shared / "007").exists()
    for i in (1, 2, 3, 5, 6):
        assert read(shared / f"{i:03}/solve/result.json")["source"] == str(i)
    if failure == "exception":
        assert (shared / "004/solve/failure.json").exists()
        with pytest.raises(RuntimeError, match="Pending or unknown"):
            fake.run("initial")
        assert len(fake.solves) == 6
