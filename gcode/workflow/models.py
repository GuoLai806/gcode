from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
AC = Annotated[str, StringConstraints(pattern=r"^AC-[0-9]{3,6}$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def project_path(name: str) -> str:
    path = PurePosixPath(name)
    if (not name or len(name) > 250 or path.is_absolute() or str(path) != name
            or any(p in {".", "..", ".git", ".gcode", ".gitmodules", ".gitattributes", ".gitignore"}
                   or p.lower().startswith((".env", "pytest.ini", "conftest.py", "pyproject.toml", "setup.cfg", "tox.ini"))
                   for p in name.split("/"))
            or not re.fullmatch(r"[A-Za-z0-9_./-]+", name)
            or any(p.startswith("-") for p in path.parts)):
        raise ValueError("invalid or protected project path")
    return name


class Criterion(Contract):
    id: AC
    description: Text


class TestCase(Contract):
    id: Identifier
    runner: Literal["unittest", "pytest"] = "unittest"
    path: str
    acceptance_ids: list[AC] = Field(min_length=1, max_length=30)
    # Worker checks run on assigned candidates only when the operator marks a
    # suite as independently runnable for one named set of acceptance IDs.
    worker: bool = False
    timeout: int = Field(default=60, ge=1, le=600)


class Spec(Contract):
    request: Text
    scope: Text
    non_goals: list[Text] = Field(default_factory=list, max_length=30)
    acceptance: list[Criterion] = Field(min_length=1, max_length=30)
    writable_files: list[str] = Field(min_length=1, max_length=120)
    tests: list[TestCase] = Field(min_length=1, max_length=30)
    max_workers: int = Field(default=3, ge=1, le=8)
    max_rework_rounds: int = Field(default=3, ge=0, le=8)
    max_schema_retries: int = Field(default=2, ge=0, le=5)
    timeout_seconds: int = Field(default=900, ge=1, le=86400)
    merge_policy: Literal["manual", "local-only"] = "manual"
    # Optional user-selected Markdown Skills, resolved and snapshotted at start.
    skills: dict[Literal["requirements", "test", "review"], str] = Field(default_factory=dict)
    clarification: str = Field(default="", max_length=8000)

    @property
    def criteria(self) -> set[str]:
        return {c.id for c in self.acceptance}

    @model_validator(mode="after")
    def check_scope(self):
        if len(self.criteria) != len(self.acceptance) or len({t.id for t in self.tests}) != len(self.tests):
            raise ValueError("duplicate acceptance or test IDs")
        if len(set(self.writable_files)) != len(self.writable_files):
            raise ValueError("duplicate writable files")
        if {ac for t in self.tests for ac in t.acceptance_ids} != self.criteria:
            raise ValueError("trusted tests must cover all and only declared acceptance IDs")
        for test in self.tests:
            project_path(test.path)
        for file in self.writable_files:
            project_path(file)
            if any(file == t.path or file.startswith(t.path + "/")
                   or t.path.startswith(file + "/") for t in self.tests):
                raise ValueError("trusted test paths cannot be writable")
        return self


class Requirements(Contract):
    interpretation: Text
    questions: list[Text] = Field(max_length=10)
    acceptance_ids: list[AC] = Field(max_length=30)


class Ticket(Contract):
    id: Identifier
    task: Text
    files: list[str] = Field(min_length=1, max_length=120)
    depends_on: list[Identifier] = Field(max_length=30)
    acceptance_ids: list[AC] = Field(min_length=1, max_length=30)


class Plan(Contract):
    approach: Text
    test_plan: Text
    tickets: list[Ticket] = Field(min_length=1, max_length=24)


def ordered_tickets(plan: Plan, spec: Spec) -> list[Ticket]:
    pending = {t.id: t for t in plan.tickets}
    if len(pending) != len(plan.tickets):
        raise ValueError("duplicate ticket ID")
    if {ac for t in plan.tickets for ac in t.acceptance_ids} != spec.criteria:
        raise ValueError("plan does not cover exactly the approved acceptance IDs")
    for t in pending.values():
        if (not set(t.files) <= set(spec.writable_files) or len(set(t.files)) != len(t.files)
                or not set(t.depends_on) <= pending.keys()):
            raise ValueError("ticket has unauthorized paths or unknown dependencies")
    ordered = []
    done = set()
    while pending:
        eligible = [t for t in pending.values() if set(t.depends_on) <= done]
        if not eligible:
            raise ValueError("ticket dependencies contain a cycle")
        for t in eligible:
            ordered.append(pending.pop(t.id))
            done.add(t.id)
    return ordered


class Finding(Contract):
    id: Identifier
    severity: Literal["blocking", "major", "minor", "info"]
    file: str
    line: int = Field(ge=1)
    description: Text
    evidence: list[str] = Field(min_length=1, max_length=30)
    acceptance_ids: list[AC] = Field(max_length=30)


class AcceptanceResult(Contract):
    id: AC
    status: Literal["pass", "fail", "blocked"]
    evidence_ids: list[str] = Field(min_length=1, max_length=30)


class ReviewResult(Contract):
    workflow_id: str
    revision: int
    reviewer_id: str
    commit: str
    verdict: Literal["pass", "fail", "blocked"]
    findings: list[Finding] = Field(max_length=50)
    acceptance_results: list[AcceptanceResult] = Field(min_length=1, max_length=30)
