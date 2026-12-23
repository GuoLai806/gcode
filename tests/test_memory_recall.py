"""Offline regression tests at the selector and interactive client boundaries."""

import asyncio
import json
from pathlib import Path

import pytest

from gcode.memory import MemoryManager, find_relevant_memories, render_reminder
from gcode.tools.base import StreamEnd, TextDelta


@pytest.fixture
def memory(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    project = tmp_path / "one"
    project.mkdir()
    monkeypatch.chdir(project)
    return MemoryManager(str(project))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class OfflineClient:
    def __init__(self):
        self.main = []
        self.selectors = []
        self.extractions = []

    async def stream(self, conversation, system="", tools=None):
        messages = "\n".join(m.content for m in conversation.history)
        if system.startswith("You are selecting memories"):
            self.selectors.append(messages)
            query = messages.splitlines()[0]
            names = [
                line.split()[1] for line in messages.splitlines()
                if line.startswith("- ") and "database" in line and "database" in query
            ]
            yield TextDelta(json.dumps({"selected_memories": names}))
        elif "记忆提取助手" in system:
            self.extractions.append(messages)
            yield TextDelta("### 用户偏好\n- concise\n### 纠正反馈\n"
                            "### 项目知识\n- database is Quartz\n### 参考资料")
        else:
            self.main.append(messages)
            yield TextDelta("ok")
        yield StreamEnd("end_turn", input_tokens=10, output_tokens=1)


@pytest.mark.asyncio
async def test_new_session_uses_selected_extraction_only(memory, monkeypatch):
    import gcode.app as app_module
    from gcode.app import GCodeApp
    from gcode.config import ProviderConfig

    client = OfflineClient()
    monkeypatch.setattr(app_module, "create_client", lambda provider: client)
    config = ProviderConfig("test", "anthropic", "https://example.invalid", "test", "test")
    write(Path("GCode.md"), "always resident")
    first = GCodeApp([config])
    async with first.run_test(size=(100, 35)):
        first.agent._loop_count = 4  # trigger production fifth-turn extraction
        await first._send_message("Be concise. Our database is Quartz.")
        async with asyncio.timeout(3):
            while not memory.project_path.exists():
                await asyncio.sleep(0.01)
        assert "Our database is Quartz" in client.extractions[0]
        assert "concise" in memory.user_path.read_text()
        assert "Quartz" in memory.project_path.read_text()
        first.session.close()

    second = GCodeApp([config])
    async with second.run_test(size=(100, 35)):
        await second._send_message("Which database?")
        assert "database is Quartz" in client.selectors[-1]
        assert "concise" not in client.selectors[-1]
        assert client.main[-1].count("database is Quartz") == 1
        assert client.main[-1].count("concise") == 1
        assert "always resident" in client.main[-1]
        assert "## Memory: project/memories.md#L2" in client.main[-1]
        await second._send_message("What is 2+2?")
        assert "Quartz" not in client.main[-1]
        assert "always resident" in client.main[-1]
        assert second.agent.total_input_tokens == 40  # two main + two side requests
        await second._dispatch_command("/memory clear")
        await second._send_message("Which database?")
        assert "concise" not in client.main[-1]
        assert "Quartz" not in client.main[-1]
        assert len(client.selectors) == 2  # no candidates, no extra call
        second.session.close()


async def recall(manager, selector):
    results = await find_relevant_memories(
        "query", manager.user_mem_dir, manager.project_mem_dir, None, None, selector
    )
    return manager.resident() + render_reminder(results, manager.resident())


@pytest.mark.asyncio
async def test_live_sources_scope_edit_delete_and_dedup(memory, tmp_path):
    memory._write_memories("### 用户偏好\n- shared\n### 项目知识\n- private")
    user = memory.user_mem_dir / "note.md"
    project = memory.project_mem_dir / "note.md"
    write(user, "---\ntype: user\ndescription: note\n---\nshared")
    write(project, "---\ntype: project\ndescription: note\n---\nprivate")
    unrelated = MemoryManager(str(tmp_path / "two"))

    async def select_all(system, message):
        keys = [line.split()[1] for line in message.splitlines() if line.startswith("- ")]
        return json.dumps({"selected_memories": keys + keys + ["/etc/passwd"]})

    initial = await recall(memory, select_all)
    assert initial.count("shared") == initial.count("private") == 1
    assert "private" not in await recall(unrelated, select_all)
    assert "shared" in await recall(unrelated, select_all)
    assert str(project) in memory.get_display_text()
    assert await recall(memory, select_all) == initial
    assert {p for p in project.parent.rglob("*")} == {project}
    memory._write_memories("### 用户偏好\n- shared\n### 项目知识\n- refreshed")
    write(project, "---\ntype: project\ndescription: change\n---\nnew note")
    updated = await recall(memory, select_all)
    assert "private" not in updated
    assert "refreshed" in updated and "new note" in updated
    project.unlink()
    memory.clear()
    cleared = await recall(memory, select_all)
    assert "refreshed" not in cleared and "new note" not in cleared
    assert "shared" in cleared  # /memory clear only owns the automatic files


@pytest.mark.asyncio
async def test_failure_and_source_change_during_selection(memory):
    memory._write_memories("### 项目知识\n- private")

    async def broken(*args):
        raise TimeoutError

    async def changed(system, message):
        memory.clear()
        key = next(line.split()[1] for line in message.splitlines() if line.startswith("- "))
        return json.dumps({"selected_memories": [key]})

    assert await recall(memory, broken) == ""
    assert await recall(memory, changed) == ""
    assert memory.load() == ""


@pytest.mark.asyncio
async def test_same_filename_and_real_file_body(memory):
    for scope, directory in (("user", memory.user_mem_dir), ("project", memory.project_mem_dir)):
        write(directory / "same.md", f"---\ntype: {scope}\ndescription: example\n---\n{scope} details")

    async def project_only(system, message):
        assert "details" not in message
        keys = [line.split()[1] for line in message.splitlines() if "[project/project]" in line]
        return json.dumps({"selected_memories": keys})

    async def ambiguous(system, message):
        return '{"selected_memories":["same.md"]}'

    assert await recall(memory, ambiguous) == ""
    reminder = await recall(memory, project_only)
    assert "project/memory/same.md" in reminder
    assert "project details" in reminder
    assert "user details" not in reminder


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["max_tokens", "aborted", "error", None])
async def test_incomplete_output_and_concurrent_clear(memory, reason):
    from gcode.conversation import ConversationManager

    memory._write_memories("### 项目知识\n- original")
    conversation = ConversationManager()
    conversation.add_system_reminder("not a user instruction")
    conversation.add_user_message("update it")

    class Client:
        async def stream(self, conv, system):
            assert "not a user instruction" not in conv.history[0].content
            yield TextDelta("### 项目知识\n- partial")
            if reason:
                yield StreamEnd(reason)

    await memory.extract(Client(), conversation, "anthropic")
    assert "original" in memory.load()
    conversation.add_user_message("update again")

    class ConcurrentClient:
        async def stream(self, conv, system):
            memory.clear()
            yield TextDelta("### 项目知识\n- stale")
            yield StreamEnd("end_turn")

    await memory.extract(ConcurrentClient(), conversation, "anthropic")
    assert memory.load() == ""


@pytest.mark.asyncio
async def test_external_links_are_not_memory_sources_or_write_targets(memory, tmp_path):
    other = MemoryManager(str(tmp_path / "two"))
    other._write_memories("### 项目知识\n- OtherProjectOnly")
    memory.project_mem_dir.mkdir(parents=True)
    memory.project_path.symlink_to(other.project_path)
    (memory.project_mem_dir / "outside.md").symlink_to(other.project_path)
    local = memory.project_path.parent / "local-note.md"
    write(local, "---\ntype: project\ndescription: local\n---\nlocal detail")
    (memory.project_mem_dir / "inside.md").symlink_to(local)
    manifests = []

    async def select(system, message):
        manifests.append(message)
        return '{"selected_memories":["outside.md", "inside.md"]}'

    result = await recall(memory, select)
    assert "local detail" in result
    assert "OtherProjectOnly" not in result + manifests[0] + memory.get_display_text() + memory.load()
    assert "outside.md" not in manifests[0]
    memory._write_memories("### 项目知识\n- overwritten")
    memory.clear()
    assert "OtherProjectOnly" in other.load()


@pytest.mark.asyncio
async def test_file_edited_while_selector_runs(memory):
    note = memory.project_mem_dir / "old.md"
    write(note, "---\ntype: project\ndescription: old\n---\nprevious")

    async def edit(system, message):
        write(note, "---\ntype: project\ndescription: other\n---\nunrelated")
        return '{"selected_memories":["old.md"]}'

    assert await recall(memory, edit) == ""


@pytest.mark.asyncio
async def test_resume_replaces_generated_memory_only(memory, monkeypatch):
    import gcode.app as app_module
    from gcode.app import GCodeApp
    from gcode.config import ProviderConfig
    from gcode.conversation import ConversationManager

    memory._write_memories("### 用户偏好\n- concise")
    client = OfflineClient()
    monkeypatch.setattr(app_module, "create_client", lambda provider: client)
    config = ProviderConfig("test", "anthropic", "https://example.invalid", "test", "test")
    app = GCodeApp([config])
    async with app.run_test(size=(100, 35)):
        old = ConversationManager()
        old.inject_long_term_memory("previous", "### 用户偏好\n- concise\n- obsolete")
        old.add_user_message("# autoMemory\nuser quote")
        old.add_system_reminder(
            "The following relevant memories from prior conversations may help:\n\n"
            "## Memory: note.md (saved today)\n\nobsolete"
        )
        for msg in old.history:
            app.session.append(msg)
        session_id = app.session.session_id
        await app._dispatch_command("/session new")
        await app._dispatch_command("/session resume " + session_id)
        await app._send_message("Hi")
        assert client.main[-1].count("concise") == 1
        assert "obsolete" not in client.main[-1]
        assert "user quote" in client.main[-1]
        app.session.close()


@pytest.mark.asyncio
async def test_extraction_cursor_tracks_replaced_history_and_sessions(memory):
    from gcode.conversation import ConversationManager, Message

    requests = []

    class Client:
        async def stream(self, conv, system):
            requests.append(conv.history[0].content.partition("## 最近对话")[2])
            yield TextDelta(f"### 项目知识\n- update {len(requests)}")
            yield StreamEnd(["end_turn", "stop", "stop_sequence"][len(requests) - 1])

    first = ConversationManager()
    first.add_user_message("before")
    first.add_assistant_message("answer")
    await memory.extract(Client(), first, "anthropic")
    await memory.extract(Client(), first, "anthropic")
    first.replace_history([Message("user", "after compaction")])
    await memory.extract(Client(), first, "anthropic")
    second = ConversationManager()
    second.add_user_message("fresh session")
    await memory.extract(Client(), second, "anthropic")
    assert len(requests) == 3
    assert "after compaction" in requests[1] and "fresh session" in requests[2]
    assert memory.load() == "### 项目知识\n- update 3"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["slow", "missing_usage", "at_limit"])
async def test_selector_accounting_before_interactive_request(memory, monkeypatch, case):
    import gcode.app as app_module
    from gcode.app import GCodeApp
    from gcode.config import ProviderConfig

    class Client(OfflineClient):
        async def stream(self, conversation, system="", tools=None):
            if system.startswith("You are selecting memories"):
                if case == "slow":
                    await asyncio.sleep(3.2)  # longer than the old UI cancellation
                yield TextDelta('{"selected_memories":["m0"]}')
                yield StreamEnd("end_turn", 10, 1, usage_valid=case != "missing_usage")
            else:
                async for event in super().stream(conversation, system, tools):
                    yield event

    client = Client()
    memory._write_memories("### 项目知识\n- database is Quartz")
    monkeypatch.setattr(app_module, "create_client", lambda provider: client)
    config = ProviderConfig("test", "anthropic", "https://example.invalid", "test", "test")
    app = GCodeApp([config], max_total_tokens=11 if case == "at_limit" else 100)
    async with app.run_test(size=(100, 35)):
        await app._send_message("Which database?")
        state = app.agent.token_budget.snapshot()
        print(case, "complete", state["usage_complete"], "total", state["observed_total"],
              "main", len(client.main))
        assert state["usage_complete"] == (case != "missing_usage")
        if case == "slow":
            assert state["observed_total"] == 22
            assert len(client.main) == 1 and "database is Quartz" in client.main[0]
        else:
            assert not client.main and not app.agent.token_budget.before_request()
        app.session.close()
