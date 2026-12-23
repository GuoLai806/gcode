from __future__ import annotations

import os
import re
import shlex
import sys
import tempfile
import uuid
from importlib.resources import files
from pathlib import Path

from gcode.agent import Agent
from gcode.permissions import DangerousCommandDetector, PathSandbox, PermissionChecker, RuleEngine
from gcode.permissions.checker import Decision
from gcode.permissions.rules import ScopedRuleView
from gcode.runtime.artifacts import ArtifactStore
from gcode.skills.parser import parse_skill_file
from gcode.tools import create_default_registry
from gcode.tools.bash import Bash
from gcode.tools.base import ToolCallComplete

from .repository import WorkflowBlocked
from .store import encode
from .test_sandbox import sandboxed_command

READS = {"ReadFile", "Glob", "Grep"}
WRITES = {"WriteFile", "EditFile"}
STAGE_SKILLS = {"requirements": "workflow-requirements", "test": "workflow-test", "review": "workflow-review"}


def load_stage_skills(spec, root):
    builtin = files("gcode.skills.builtins")
    rendered = {}
    for role, name in STAGE_SKILLS.items():
        source = spec.skills.get(role)
        path = root / source if source else Path(str(builtin / name / "SKILL.md"))
        skill = parse_skill_file(path)
        rendered[role] = {"name": skill.name, "prompt": skill.prompt_body}
    return rendered


class StageAgent(Agent):
    def __init__(self, *args, writable=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.writable = set(writable)
        self.denials = {}

    def _normalize_tool_call(self, call):
        if not self.registry.is_enabled(call.tool_name):
            self.denials.setdefault(call.tool_name, "tool is unavailable to this role")
        return super()._normalize_tool_call(call)

    def _permission_decision(self, tool, arguments):
        effect = self._stage_permission(tool, arguments)
        if effect.effect != "allow":
            self.denials.setdefault(tool.name, effect.reason)
        return effect

    def _stage_permission(self, tool, arguments):
        if tool.name not in READS | WRITES | {"Bash", "WorkerLog"}:
            return Decision(effect="deny", reason="Tool is excluded from workflow roles")
        if tool.name == "Bash":
            return super()._permission_decision(tool, arguments)
        root = Path(self.work_dir)
        value = arguments.get("file_path", arguments.get("path", "."))
        path = self.execution_context().resolve_path(value)
        if not path.is_relative_to(root):
            return Decision(effect="deny", reason="Outside workflow workspace")
        relative = path.relative_to(root)
        if any(p in {".git", ".gcode"} or p.lower().startswith(".env") for p in relative.parts):
            return Decision(effect="deny", reason="Private runtime or configuration path")
        if tool.name in WRITES and (str(relative) not in self.writable
                or (path.is_file() and path.stat().st_nlink != 1)):
            return Decision(effect="deny", reason="Not in the assigned write scope")
        return super()._permission_decision(tool, arguments)


class Roles:
    def __init__(self, repo, provider, client, mode, budget, workflow_id):
        self.repo = repo
        self.provider = provider
        self.client = client
        self.mode = mode
        self.budget = budget
        self.workflow_id = workflow_id
        self.artifacts = ArtifactStore(repo.runtime / "artifacts")
        root = repo.root
        self.rules = RuleEngine(Path.home() / ".gcode" / "permissions.yaml",
                                root / ".gcode" / "permissions.yaml",
                                root / ".gcode" / "permissions.local.yaml")

    def agent(self, workspace, *, writable=(), skill=None, test_temp=None):
        registry = create_default_registry()
        for tool in registry.list_tools():
            if tool.name not in (READS | (WRITES if writable else set())):
                registry.disable(tool.name)
        if test_temp is not None:
            # Tests are executed only by the harness, never in a model tool registry.
            registry = type(registry)()
            environment = {
                key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL")
                if key in os.environ
            }
            environment.update(HOME=str(test_temp), TMPDIR=str(test_temp), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
            registry.register(Bash(command_environment=environment))

        checker = PermissionChecker(
            DangerousCommandDetector(), PathSandbox(str(workspace)),
            ScopedRuleView(self.rules, workspace, self.repo.root), self.mode,
        )
        agent = StageAgent(self.client, registry, self.provider.protocol,
                           work_dir=str(self.repo.root), permission_checker=checker,
                           context_window=self.provider.get_context_window(),
                           max_iterations=24, writable=writable,
                           system_prompt=self.role_prompt(writable))
        # Keep Agent journals and tool evidence outside candidate worktrees.
        agent.parent_id = self.workflow_id
        agent.session_id = agent.agent_id + "-" + uuid.uuid4().hex
        agent.work_dir = str(workspace)
        agent.token_budget = self.budget
        if skill:
            agent.activate_skill(skill["name"], skill["prompt"])
        return agent

    @staticmethod
    def role_prompt(writable):
        base = ("You are one stage in the GCode development workflow. Use only the tools "
                "declared for this call. Use exact repository-relative filenames. The harness "
                "owns phase transitions, tests, Git and delivery. Finish only the assigned stage. ")
        if writable:
            return base + ("Read each existing file before editing. Write only the exact paths "
                           "in your ticket. Do not edit tests outside your ticket or run shell commands.")
        return base + ("You have read-only access. Answer using the requested output schema. "
                       "Do not invoke a file write, shell command or additional agent.")

    def artifact(self, data):
        return self.artifacts.put(data)["artifact_id"]

    async def test(self, case, candidate, revision, attempt, skill):
        workspace = Path(candidate["workspace"])
        self.repo.verify(candidate)
        if case.runner == "unittest":
            if not (workspace / case.path).is_dir():
                raise WorkflowBlocked("unittest selector must be a directory")
            code = ("import unittest,os,sys\nsys.path.insert(0,os.getcwd())\n"
                    "result=unittest.main(module=None,exit=False).result\n"
                    "print('GCode tests executed:',result.testsRun-len(result.skipped))\n"
                    "sys.exit(not result.wasSuccessful() or bool(result.skipped or result.expectedFailures))")
            args = ["-c", code, "discover", "-s", case.path, "-p", "test*.py"]
        else:
            code = ("import pytest,os,sys\nsys.path.insert(0,os.getcwd())\n"
                    "class Evidence:\n"
                    "  passed=0\n"
                    "  skipped=0\n"
                    "  def pytest_collectreport(self,report):\n"
                    "    self.skipped+=int(report.skipped)\n"
                    "  def pytest_runtest_logreport(self,report):\n"
                    "    self.passed+=int(report.when=='call' and report.passed)\n"
                    "    self.skipped+=int(report.skipped or hasattr(report,'wasxfail'))\n"
                    "evidence=Evidence()\n"
                    "result=pytest.main(sys.argv[1:],plugins=[evidence])\n"
                    "print('GCode tests executed:',evidence.passed)\n"
                    "sys.exit(result or bool(evidence.skipped))")
            args = ["-c", code, "-p", "no:cacheprovider", case.path]
        temp_root = self.repo.runtime / "test-tmp"
        temp_root.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
            command = shlex.join(sandboxed_command([sys.executable, "-I", "-B", *args], workspace, temporary))
            agent = self.agent(workspace, skill=skill, test_temp=temporary)
            call = ToolCallComplete(uuid.uuid4().hex, "Bash", {"command": command, "timeout": case.timeout})
            result = await agent._execute_tool_noninteractive(call)
        details = result.details or {}
        self.repo.verify(candidate)
        receipt = {
            "case": case.id, "acceptance_ids": case.acceptance_ids,
            "revision": revision, "attempt": attempt, "commit": candidate["commit"],
            "tree": candidate["tree"], "command": command, "exit_code": details.get("exit_code"),
            "delivery": details.get("delivery_state", "not_dispatched"),
            "log": self.artifact(result.output), "agent": agent.agent_id, "call": call.tool_id,
            "skill": self.artifact(encode(skill)),
            "streams": [{k: a[k] for k in ("artifact_id", "stream", "complete")}
                        for a in details.get("artifacts", [])],
        }
        # unittest returns zero when it collected nothing.
        receipt["passed"] = (receipt["delivery"] == "delivered" and receipt["exit_code"] == 0
                             and not result.is_error
                             and bool(re.search(r"(?m)^GCode tests executed: [1-9][0-9]*$", result.output)))
        receipt["id"] = self.artifact(encode(receipt))
        return receipt
