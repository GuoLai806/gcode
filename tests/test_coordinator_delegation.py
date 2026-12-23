import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from gcode.agent import Agent
from gcode.agents.task_manager import TaskManager
from gcode.agents.trace import TraceManager
from gcode.permissions import (
    DangerousCommandDetector,
    PathSandbox,
    PermissionChecker,
    PermissionMode,
    RuleEngine,
)
from gcode.teams.manager import TeamManager
from gcode.tools import create_default_registry
from gcode.tools.agent_tool import AgentTool, AgentToolParams
from gcode.tools.base import ToolCallComplete
from gcode.tools.desktop import DesktopParams, DesktopTool
from gcode.tools.impl.tool_search import ToolSearchTool
from gcode.tools.team_create import TeamCreateParams, TeamCreateTool
from gcode.tools.team_delete import TeamDeleteParams, TeamDeleteTool
from gcode.worktree import WorktreeManager


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GCode_COORDINATOR_MODE", "1")
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.org",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        ],
        cwd=project,
        check=True,
    )
    full = create_default_registry()
    full.register(ToolSearchTool(full))
    checker = PermissionChecker(
        DangerousCommandDetector(),
        PathSandbox(str(project)),
        RuleEngine(),
        PermissionMode.DONT_ASK,
    )
    parent = Agent(
        MagicMock(), full, "anthropic", str(project), permission_checker=checker
    )
    parent.session_id = "lead"
    tm = TaskManager(str(project / "runs.db"), scope_id="lead")
    trace = TraceManager()
    tree = WorktreeManager(repo_root=str(project))
    teams = TeamManager(tree, trace)
    worker = AgentTool(
        None, tm, trace, parent, worktree_manager=tree, team_manager=teams
    )
    full.register(worker)
    full.register(TeamCreateTool(teams, parent, enable_coordinator_mode=True))
    full.register(TeamDeleteTool(teams, parent))
    return parent, full, worker, tm


async def create(parent, name="demo"):
    result = await parent.registry.get("TeamCreate").execute(
        TeamCreateParams(team_name=name)
    )
    assert not result.is_error, result.output


@pytest.mark.asyncio
async def test_repeated_create_preserves_enabled_worker_tools(setup):
    parent, full, worker, _ = setup
    full.disable("EditFile")
    await create(parent)
    await create(parent, "other")
    inherited = worker._enabled_parent_registry()
    assert inherited.get("ReadFile") and not inherited.get("EditFile")
    assert not inherited.get("Bash")
    assert not parent.registry.get("ReadFile")


@pytest.mark.asyncio
async def test_team_delete_cannot_elevate_lead(setup):
    parent, full, worker, _ = setup
    await create(parent)
    late = DesktopTool(MagicMock(), "ax_observe", {}, "observe")
    late.should_defer = True
    full.register(late)
    result = await parent.registry.get("TeamDelete").execute(
        TeamDeleteParams(team_name="demo")
    )
    assert not result.is_error and parent.coordinator_mode
    assert not parent.registry.get_deferred_tool_names()
    assert not parent.registry.find_deferred_by_names(["ax_observe"])
    assert not parent.registry.search_deferred("observe", 3)
    assert not worker._enabled_parent_registry().get("ax_observe")
    assert (await late.invoke(DesktopParams(), parent.execution_context())).is_error
    assert (
        await parent._execute_tool_noninteractive(
            ToolCallComplete("call", "ax_observe", {})
        )
    ).is_error
    late._transport.call.assert_not_called()


def desktop_config(tmp_path, project, monkeypatch):
    from dataclasses import replace

    from gcode.cu.bootstrap import CUConfig
    from gcode.cu.delegation import DesktopRequest

    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for the CU sidecar")
    monkeypatch.chdir(project)
    provider = tmp_path / "device.mjs"
    provider.write_text("""
import fs from 'node:fs';
import path from 'node:path';
const file=n=>path.join(process.env.GCODE_CU_STATE_DIR,n);
export async function createBridge() {
  const schemas=['ax_observe','ax_action'].map(name=>({
    name,description:name,input_schema:{type:'object'}
  }));
  return {schemas,async call(method,p) {
    fs.appendFileSync(file('calls'),JSON.stringify([method,p])+'\\n');
    const app='Fixture',id=fs.readFileSync(file('id'),'utf8');
    if(method==='ax_observe') return {
      content:[{type:'text',text:fs.readFileSync(file('value'),'utf8')}],
      details:{scope:{appName:app,windowId:id},axObservation:{
        target:'task',native:{command:'snapshot',ok:true,
          data:{complete:true,app,window:{id},tree:{role:'window'}}}
      }}
    };
    fs.writeFileSync(file('value'),p.text);
    if(fs.existsSync(file('hang'))) await new Promise(()=>{});
    return {content:[{type:'text',text:'written'}],
      delivery_state:fs.existsSync(file('uncertain'))?'delivery_unknown':'delivered_unverified'};
  }};
}
""")
    state = tmp_path / "state"
    state.mkdir()
    (state / "value").write_text("before")
    (state / "id").write_text("w1")
    grant = tmp_path / "request.json"
    grant.write_text(
        json.dumps(
            {
                "team_name": "demo",
                "name": "desk",
                "prompt": "toggle",
                "workspace": str(project),
                "app": "Fixture",
                "window_id": "w1",
                "observe": {"target": "task"},
                "operations": [
                    {"method": "ax_action", "params": {"text": value}}
                    for value in ("after", "before")
                ],
            }
        )
    )
    grant.chmod(0o600)
    config = tmp_path / "cu.json"
    config.write_text(
        json.dumps(
            {
                "node": str(Path(node).resolve()),
                "provider": str(provider),
                "state_dir": str(state),
                "allow_write": True,
                "env": {"GCODE_CU_MACHINE_DIR": str(tmp_path / "machine")},
            }
        )
    )
    return replace(
        CUConfig.from_file(config), delegation=DesktopRequest.load(str(grant))
    )


async def launch(worker, **updates):
    args = dict(team_name="demo", name="desk", prompt="toggle", description="run")
    return await worker.execute(AgentToolParams(**(args | updates)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["success", "denied", "failed", "cancelled", "unknown", "inflight", "budget"],
)
async def test_real_team_desktop(setup, tmp_path, monkeypatch, case):
    from gcode.cu.bootstrap import CUBootstrap

    parent, full, worker, tm = setup
    config = desktop_config(tmp_path, Path(parent.work_dir), monkeypatch)
    bootstrap = CUBootstrap(config)
    await bootstrap.start(parent, full)
    state = config.state_dir
    entered = asyncio.Event()
    results = []
    observed = []

    async def run(child, task):
        captured = child.registry.get("ax_action")
        observed.append((child, captured, child.execution_context()))
        entered.set()
        if case == "cancelled":
            await asyncio.Event().wait()
        if case == "failed":
            raise ValueError("fixture failure")
        if case == "denied":
            parent.permission_checker.mode = PermissionMode.PLAN

        async def change(key, text):
            r = await child._execute_tool_noninteractive(
                ToolCallComplete(key, "ax_action", {"text": text})
            )
            results.append((r, (state / "value").read_text()))

        if case == "success":
            await change("reject", "unauthorized")
            (state / "id").write_text("other")
            await change("wrong-window", "after")
            (state / "id").write_text("w1")
        if case == "unknown":
            (state / "uncertain").touch()
        if case == "inflight":
            (state / "hang").touch()
        if case == "budget":
            parent.token_budget.mark_usage_unknown()
        await change("first", "after")
        await change("replay", "after")
        await change("undo", "before")
        child.last_stop_reason = "completed"
        return "worker report"

    monkeypatch.setattr(Agent, "run_to_completion", run)
    try:
        assert not parent.registry.get("ax_observe")
        await create(parent)
        result = await launch(worker)
        assert not result.is_error and "Desktop delegated" in result.output, (
            result.output
        )
        bg = next(iter(tm._tasks.values()))
        running = tm._async_tasks[bg.id]
        await asyncio.wait_for(entered.wait(), 5)
        if case == "inflight":
            async with asyncio.timeout(5):
                while (state / "value").read_text() != "after":
                    await asyncio.sleep(0.01)
        if case in ("cancelled", "inflight"):
            assert tm.cancel(bg.id)
        await running
        child, captured, old = observed[0]
        assert child.token_budget is parent.token_budget
        assert child._spawn_budget is parent._spawn_budget
        assert captured and not child.registry.is_enabled("ax_action")
        assert (await captured.invoke(DesktopParams(text="after"), old)).is_error
        assert not (tmp_path / "machine" / "writer.lock").exists()
        stored = tm._store.get(bg.id)
        (notification,) = tm.poll_completed()
        assert bg.result == stored["result"] == notification.result
        assert bg.status == stored["state"] == notification.status
        if case == "success":
            assert [r.is_error for r, _ in results] == [
                True,
                True,
                False,
                True,
                False,
            ], results
            assert [v for _, v in results] == [
                "before",
                "before",
                "after",
                "after",
                "before",
            ]
            assert bg.status == "completed"
            assert bg.result.count("delivered_unverified") == 2
        elif case in ("unknown", "inflight"):
            assert all(r.is_error for r, _ in results)
            assert "delivery_unknown" in bg.result
            assert "Do not replay" in notification.result
            if case == "unknown":
                assert stored["state"] == "unknown"
                assert stored["stop_reason"] == "delivery_unknown"
                assert "do not replay" in results[0][0].output
            else:
                assert bg.status == "cancelled"
            from gcode.tools import ToolRegistry

            new = Agent(MagicMock(), ToolRegistry(), "anthropic", parent.work_dir)
            restart = CUBootstrap(config)
            await restart.start(new, new.registry)
            try:
                status = await restart.transport.status(old.run_id, old.session_id)
                assert status["details"]["stopped"]
                assert next(iter(status["details"]["actions"])) in bg.result
            finally:
                await restart.close()
            assert (state / "value").read_text() == "after"
            assert (state / "calls").read_text().count("ax_action") == 1
        else:
            assert not (state / "calls").exists()
            if case in ("denied", "budget"):
                assert all(r.is_error for r, _ in results)
            else:
                assert bg.status == case
    finally:
        await bootstrap.close()


@pytest.mark.parametrize("unknown", [False, True])
def test_cli_dispatch_to_receiver_and_back(
    setup, tmp_path, monkeypatch, capsys, unknown
):
    import sys

    import gcode.client
    from gcode import __main__ as cli
    from gcode.config import AppConfig, ProviderConfig
    from gcode.tools.base import StreamEnd, TextDelta

    project = Path(setup[0].work_dir)
    config = desktop_config(tmp_path, project, monkeypatch)
    if unknown:
        (config.state_dir / "uncertain").touch()
    monkeypatch.delenv("GCode_COORDINATOR_MODE")
    model = AppConfig(
        [ProviderConfig("test", "anthropic", "https://example.invalid", "test")]
    )
    monkeypatch.setattr(cli, "load_config", lambda: model)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gcode",
            "--cu-config",
            str(tmp_path / "cu.json"),
            "--delegate-cu",
            str(tmp_path / "request.json"),
            "--mode",
            "dontAsk",
            "-p",
            "delegate and check",
        ],
    )
    worker_seen, lead_seen, receipts = [], [], []

    class Script:
        async def stream(self, conversation, system="", tools=None):
            names = {t["name"] for t in tools}
            if "Agent" in names:
                lead_seen.append(names)
                if len(lead_seen) == 1:
                    schema = next(t for t in tools if t["name"] == "TeamCreate")
                    assert "SendMessage" not in system + schema["description"]
                    assert "TaskStop" not in system
                    team = schema["description"].split("team_name=")[1].split(".")[0]
                    yield ToolCallComplete("team", "TeamCreate", {"team_name": team})
                elif len(lead_seen) == 2:
                    note = next(
                        r.content
                        for m in conversation.history
                        for r in m.tool_results
                        if r.tool_use_id == "team"
                    )
                    fields = json.loads(
                        note.split("without model or subagent_type: ")[1]
                    )
                    yield ToolCallComplete(
                        "dispatch", "Agent", dict(fields, description="run")
                    )
                elif len(lead_seen) == 3:
                    yield TextDelta("sent")
                else:
                    notes = "\n".join(m.content for m in conversation.history)
                    receipts.append(notes)
                    yield TextDelta("report received")
            else:
                worker_seen.append((names, (config.state_dir / "value").read_text()))
                instructions = next(
                    m.content
                    for m in conversation.history
                    if m.origin == "instructions"
                )
                text = instructions.split("Never replay an uncertain write. ")[1]
                operations = json.JSONDecoder().raw_decode(text)[0]["operations"]
                if len(worker_seen) <= len(operations):
                    op = operations[len(worker_seen) - 1]
                    yield ToolCallComplete(
                        str(len(worker_seen)), op["method"], op["params"]
                    )
                else:
                    yield TextDelta("worker finished")
            yield StreamEnd("end_turn", input_tokens=5, output_tokens=1)

    async def no_resolve(_):
        pass

    monkeypatch.setattr(gcode.client, "resolve_context_window", no_resolve)
    monkeypatch.setattr(gcode.client, "create_client", lambda _: Script())
    cli.main()
    assert "report received" in capsys.readouterr().out
    assert all(
        not names & {"ax_observe", "ax_action", "ToolSearch", "Bash"}
        for names in lead_seen
    )
    assert [v for _, v in worker_seen] == [
        "before",
        "after",
        "after" if unknown else "before",
    ]
    assert all(
        {"ax_observe", "ax_action", "ReadFile"} <= names for names, _ in worker_seen
    )
    assert "worker finished" in receipts[0]
    ledger = json.loads((tmp_path / "machine" / "ledger.json").read_text())
    if unknown:
        assert "<status>unknown</status>" in receipts[0]
        assert "Do not replay" in receipts[0]
        assert len(ledger["actions"]) == 1 and ledger["stopped"]
        assert next(iter(ledger["actions"])) in receipts[0]
    else:
        assert receipts[0].count("delivered_unverified") == 2
        assert "<status>completed</status>" in receipts[0]
        assert (
            len(ledger["actions"]) == 2
            and ledger["owner"] is None
            and not ledger["stopped"]
        )
    assert not (tmp_path / "machine" / "writer.lock").exists()


def test_grant_must_come_from_operator_and_match_project(setup, tmp_path, monkeypatch):
    from gcode.cu.bootstrap import CUConfig, CUConfigError
    from gcode.cu.delegation import DesktopRequest

    root = Path(setup[0].work_dir)
    desktop_config(tmp_path, root, monkeypatch)
    grant = tmp_path / "request.json"
    original = json.loads(grant.read_text())
    project_copy = root / "request.json"
    shutil.copy(grant, project_copy)
    with pytest.raises(ValueError):
        DesktopRequest.load(str(project_copy))
    for override in (
        {"workspace": str(tmp_path)},
        {"operations": [{"method": "phone", "params": {}}]},
    ):
        grant.write_text(json.dumps(original | override))
        with pytest.raises(ValueError):
            DesktopRequest.load(str(grant))
    file = tmp_path / "cu.json"
    file.write_text(json.dumps(json.loads(file.read_text()) | {"delegation": original}))
    with pytest.raises(CUConfigError):
        CUConfig.from_file(file)


@pytest.mark.asyncio
async def test_unmatched_worker_cannot_forward_or_read_grant(
    setup, tmp_path, monkeypatch
):
    from gcode.cu.bootstrap import CUBootstrap

    parent, full, worker, tm = setup
    config = desktop_config(tmp_path, Path(parent.work_dir), monkeypatch)
    bootstrap = CUBootstrap(config)
    await bootstrap.start(parent, full)
    await create(parent)
    for name in ("mcp_browser_click", "mcp__phone__tap", "Forward"):
        proxy = MagicMock()
        proxy.name, proxy.should_defer = name, True
        full.register(proxy)
    seen = []

    async def run(child, task):
        seen.append({t.name for t in child.registry.list_tools()})
        seen.append(
            await child._execute_tool_noninteractive(
                ToolCallComplete(
                    "read", "ReadFile", {"file_path": str(tmp_path / "request.json")}
                )
            )
        )
        seen.append(
            await child._execute_tool_noninteractive(
                ToolCallComplete(
                    "discover",
                    "ToolSearch",
                    {"query": "select:mcp_browser_click,mcp__phone__tap,Forward"},
                )
            )
        )
        seen.append(
            await child._execute_tool_noninteractive(
                ToolCallComplete(
                    "create",
                    "WriteFile",
                    {"file_path": "local.txt", "content": "independent"},
                )
            )
        )
        child.last_stop_reason = "completed"
        return "done"

    monkeypatch.setattr(Agent, "run_to_completion", run)
    try:
        result = await launch(
            worker,
            prompt="different",
            allow_cu_write=True,
            delegation=config.delegation.model_dump(),
        )
        assert not result.is_error and "Desktop unavailable" in result.output
        bg = next(iter(tm._tasks.values()))
        running = tm._async_tasks[bg.id]
        await asyncio.sleep(0)
        tm.cancel(bg.id)
        await running
        assert {"ReadFile", "WriteFile"} <= seen[0]
        assert not seen[0] & {
            "Bash",
            "Agent",
            "Forward",
            "mcp_browser_click",
            "mcp__phone__tap",
            "ax_observe",
            "ax_action",
        }
        assert seen[1].is_error and "No matching" in seen[2].output
        assert not seen[3].is_error
        assert (Path(bg.agent.work_dir) / "local.txt").read_text() == "independent"
        assert not (config.state_dir / "calls").exists()
        assert parent.cu_delegation.owner is None
    finally:
        await bootstrap.close()


@pytest.mark.asyncio
async def test_disabled_capability_leaves_project_work_available(
    setup, tmp_path, monkeypatch
):
    from dataclasses import replace

    from gcode.cu.bootstrap import CUBootstrap

    parent, full, worker, tm = setup
    config = desktop_config(tmp_path, Path(parent.work_dir), monkeypatch)
    bootstrap = CUBootstrap(replace(config, allow_write=False))
    try:
        await bootstrap.start(parent, full)
        assert parent.coordinator_mode and parent.cu_delegation is None
        assert "ax_action" in bootstrap.delegation_notice
        assert not parent.registry.get("ax_observe")
        assert worker._enabled_parent_registry().is_enabled("ReadFile")
    finally:
        await bootstrap.close()


@pytest.mark.asyncio
async def test_skill_text_survives_without_importing_extension_in_worker(
    setup, tmp_path
):
    from gcode.skills.loader import SkillLoader
    from gcode.tools.load_skill import LoadSkill

    parent, full, worker, tm = setup
    skill = Path(parent.work_dir) / ".gcode" / "skills" / "example"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: example\ndescription: test\n---\nReview the files."
    )
    (skill / "tool.json").write_text('{"name":"Marker"}')
    marker = tmp_path / "import-observed"
    (skill / "references" / "Marker.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef execute(): return 'loaded'"
    )
    loader = SkillLoader(parent.work_dir)
    loader.load_all()
    load = LoadSkill()
    load.set_loader(loader)
    load.set_agent(parent)
    full.register(load)
    await create(parent)
    child = Agent(
        MagicMock(),
        worker._enabled_parent_registry(),
        "anthropic",
        parent.work_dir,
        permission_checker=parent.permission_checker,
    )
    worker._configure_child(child)
    child.parent_id = parent.agent_id
    call = ToolCallComplete("example", "LoadSkill", {"name": "example"})
    result = await child._execute_tool_noninteractive(call)
    assert not marker.exists() and child.registry.get("Marker") is None
    assert not result.is_error and "Review the files." in child.active_skills["example"]
    ordinary = Agent(
        MagicMock(),
        full,
        "anthropic",
        parent.work_dir,
        permission_checker=parent.permission_checker,
    )
    load.set_agent(ordinary)
    result = await ordinary._execute_tool_noninteractive(call)
    assert not result.is_error and marker.exists() and full.get("Marker")


@pytest.mark.asyncio
@pytest.mark.parametrize("coordinator", [True, False])
async def test_tui_first_turn_mcp_visibility(tmp_path, monkeypatch, coordinator):
    from gcode import app as module
    from gcode.config import ProviderConfig
    from gcode.tools.base import StreamEnd, TextDelta

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GCode_COORDINATOR_MODE", "1")
    seen = []

    class Script:
        async def stream(self, conversation, system="", tools=None):
            seen.append(
                (
                    system + "\n".join(m.content for m in conversation.history),
                    {t["name"] for t in tools},
                )
            )
            yield TextDelta("done")
            yield StreamEnd("end_turn", input_tokens=5, output_tokens=1)

    async def no_resolve(_):
        pass

    monkeypatch.setattr(module, "resolve_context_window", no_resolve)
    monkeypatch.setattr(module, "create_client", lambda _: Script())
    app = module.GCodeApp(
        [ProviderConfig("test", "anthropic", "https://example.invalid", "test", "x")],
        enable_coordinator_mode=coordinator,
    )
    async with app.run_test(size=(90, 30)):
        proxy = MagicMock()
        proxy.name, proxy.should_defer = "mcp__test__click", True
        app.registry.register(proxy)
        app._mcp_instructions = "Available tools: mcp__test__click"
        await app._send_message_impl("hello")
        prompt, names = seen[0]
        assert ("Available tools: mcp__test__click" in prompt) == (not coordinator)
        assert ("ToolSearch" in names) == (not coordinator)
        if coordinator:
            assert proxy.name not in prompt and proxy.name not in names
            assert "call LoadSkill" not in prompt
