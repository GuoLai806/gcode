"""One operator-selected task on the current project's in-process team."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from gcode.cu.transport import WRITES, CUError
from gcode.worktree.slug import flatten_slug, validate_slug


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    method: Literal["ax_query", "ax_action", "window_keyboard"]
    params: dict[str, Any]


class DesktopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace: str
    team_name: str = Field(pattern=r"^[a-z0-9_][a-z0-9_-]*$")
    name: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    app: str = Field(min_length=1)
    window_id: str | int
    observe: dict[str, Any]
    operations: list[Operation] = Field(default_factory=list)

    @property
    def methods(self) -> set[str]:
        return {"ax_observe"} | {op.method for op in self.operations}

    @property
    def worktree(self) -> Path:
        slug = flatten_slug(f"team-{self.team_name}/{self.name}")
        return Path(self.workspace) / ".gcode" / "worktrees" / slug

    @classmethod
    def load(cls, path: str) -> DesktopRequest:
        # Project workers can read and edit project files. Never read a grant
        # from that tree, or reload a mutable file at dispatch time.
        source = Path(path).resolve(strict=True)
        if source.is_relative_to(Path.cwd()):
            raise ValueError("Keep the delegation outside the project")
        with source.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise ValueError("Use a private delegation file")

            def unique(pairs):
                result = dict(pairs)
                if len(result) != len(pairs):
                    raise ValueError("Duplicate delegation field")
                return result

            data = json.load(stream, object_pairs_hook=unique)
        json.dumps(data, allow_nan=False)
        request = cls.model_validate(data)
        if (
            Path(request.workspace) != Path.cwd()
            or not request.window_id
            or not request.prompt.strip()
            or validate_slug(f"team-{request.team_name}/{request.name}")
        ):
            raise ValueError("Invalid delegation scope")
        return request


def _same(left, right) -> bool:
    # Python equality treats True and 1 as identical. The provider does not.
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


class DesktopDelegation:
    def __init__(self, request: DesktopRequest, parent, bootstrap):
        self.request = request
        self.parent = parent
        self.bootstrap = bootstrap
        self.root = parent.execution_context()
        self.owner = None
        self.worker = None
        self.task = None
        self.index = 0
        self.receipts: list[str] = []
        self.pending: str | None = None

    def matches(self, params, team, name: str) -> bool:
        req = self.request
        return (
            self.owner is None
            and self.root.cwd == Path(req.workspace)
            and self.parent.coordinator_mode
            and self.parent.execution_context() == self.root
            and team.lead_agent_id == self.root.run_id
            and team.name == params.team_name == req.team_name
            and params.name == name == req.name
            and params.prompt == req.prompt
            and not params.subagent_type
            and not params.model
        )

    def bind(self, worker, task):
        self.worker = worker
        self.task = task
        worker.cu_delegation = self
        self.owner = worker.execution_context()
        self.bootstrap._owner = (self.owner.run_id, self.owner.session_id)

    def revoke(self):
        self.task = None
        for method in self.request.methods:
            self.worker.registry.disable(method)
        self.worker.cu_delegation = None

    def _check(self, ctx, method, params):
        parent = self.parent
        source = parent._full_registry
        tool = source.get(method) if source else None
        if (
            self.task is None
            or self.task is not asyncio.current_task()
            or self.task.cancelling()
            or replace(ctx, tool_call_id="") != self.owner
            or ctx.parent_run_id != self.root.run_id
            or ctx.cwd != self.request.worktree
            or parent.execution_context() != self.root
            or self.worker.execution_context() != self.owner
            or not self.worker.token_budget.before_request()
            or not tool
            or not source.is_enabled(method)
            or not self.worker.registry.is_enabled(method)
            or getattr(tool, "_transport", None) is not self.bootstrap.transport
            or parent._permission_decision(tool, params).effect != "allow"
            or self.worker._permission_decision(tool, params).effect != "allow"
            or (method in WRITES and (not parent.allow_cu_write or self.pending))
        ):
            raise CUError(
                "SCOPE_DENIED", "Desktop delegation is inactive or out of scope"
            )

    async def call(self, tool, params, ctx):
        method = tool.method
        req = self.request
        self._check(ctx, method, params)
        if tool is not self.worker.registry.get(method):
            raise CUError("SCOPE_DENIED", "Tool is not bound to this task")
        if method == "ax_observe":
            if not _same(params, req.observe):
                raise CUError(
                    "SCOPE_DENIED", "Observation is outside the authorized scope"
                )
        elif (
            self.index >= len(req.operations)
            or req.operations[self.index].method != method
            or not _same(params, req.operations[self.index].params)
        ):
            raise CUError("SCOPE_DENIED", "Not the next authorized operation")

        transport = self.bootstrap.transport
        ids = {"run_id": ctx.run_id, "session_id": ctx.session_id}
        if method in WRITES:
            status = await transport.status(**ids)
            if (
                not status.get("ok")
                or status.get("details", {}).get("stopped") is not False
            ):
                raise CUError(
                    "WRITES_STOPPED", "Inspect prior desktop receipts before writing"
                )
        self._check(ctx, "ax_observe", req.observe)
        snapshot = await transport.call("ax_observe", req.observe, **ids)
        details = snapshot.get("details", {})
        scope = details.get("scope", {})
        observation = details.get("axObservation", {})
        native = observation.get("native", {})
        data = native.get("data", {})
        if not (
            snapshot.get("ok")
            and observation.get("target") == "task"
            and native.get("ok") is True
            and native.get("command") == "snapshot"
            and data.get("complete") is True
            and data.get("tree", {}).get("role")
            in {"window", "dialog", "alertdialog", "sheet", "popover"}
            and data.get("app") == scope.get("appName") == req.app
            and _same(scope.get("windowId"), req.window_id)
            and _same(data.get("window", {}).get("id"), req.window_id)
        ):
            raise CUError("TARGET_MISMATCH", "Cannot verify the authorized task window")
        if method == "ax_observe":
            return snapshot
        self._check(ctx, method, params)
        self.index += 1
        if method not in WRITES:
            return await transport.call(method, params, **ids)

        action_id = self.pending = str(uuid.uuid4())
        # Cancellation may arrive after dispatch. Retain the action ID even then.
        self.receipts.append(f"{method} {action_id} delivery_unknown")
        result = await transport.call(method, params, action_id=action_id, **ids)
        state = result.get("delivery_state", "delivery_unknown")
        if state == "delivery_unknown":
            try:
                status = await transport.status(**ids)
            except CUError:
                status = {}
            action = status.get("details", {}).get("actions", {}).get(action_id, {})
            state = action.get("state", "delivery_unknown")
            result["ok"] = False
            result["content"] = [
                {
                    "type": "text",
                    "text": f"Delivery uncertain. Receipt {action_id}: {state}. Inspect the window; do not replay.",
                }
            ]
        else:
            self.pending = None
        self.receipts[-1] = f"{method} {action_id} {state}"
        result["action_id"] = action_id
        return result
