"""Offline selector + main request measurements. Use an isolated HOME and TMPDIR."""
import asyncio
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

import gcode.app as app_module
from gcode.app import GCodeApp
from gcode.config import ProviderConfig
from gcode.tools.base import StreamEnd, TextDelta


class Recorder:
    async def stream(self, conversation, system="", tools=None):
        messages = "\n".join(m.content for m in conversation.history)
        if system.startswith("You are selecting memories"):
            self.side.append(len(system) + len(messages))
            keys = [line.split()[1] for line in messages.splitlines()
                    if line.startswith("- ") and "database is Quartz" in line
                    and "database" in messages.splitlines()[0]]
            yield TextDelta(json.dumps({"selected_memories": keys}))
        else:
            self.main = len(system) + len(messages)
            self.found = "database is Quartz" in messages
            self.sent = time.perf_counter()
            yield TextDelta("ok")
        yield StreamEnd("end_turn", input_tokens=10, output_tokens=1)


async def measure():
    recorder = Recorder()
    app_module.create_client = lambda provider: recorder
    config = ProviderConfig("test", "anthropic", "https://example.invalid", "test", "test")
    project = Path.cwd() / "project"
    project.mkdir()
    os.chdir(project)
    Path(".gcode").mkdir()
    Path(".gcode/memories.md").write_text(
        "### 项目知识\n- database is Quartz\n" +
        "".join(f"- service {i} uses test fixture {i:03d} for deployment\n" for i in range(50))
    )
    Path.home().joinpath(".gcode").mkdir(exist_ok=True)
    Path.home().joinpath(".gcode/memories.md").write_text("### 用户偏好\n- concise\n")
    for question, n in [("Which database?", 1), ("Where is persistent state kept?", 1),
                        ("What is 2+2?", 10)]:
        durations = []
        for _ in range(n):
            app = GCodeApp([config])
            async with app.run_test(size=(100, 35)):
                recorder.side = []
                started = time.perf_counter()
                await app._send_message(question)
                durations.append(round(1000 * (recorder.sent - started), 2))
                app.session.close()
        print(json.dumps(dict(query=question, main_chars=recorder.main,
                              selector_chars=recorder.side, found=recorder.found,
                              to_main_ms=durations, median_ms=statistics.median(durations))))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        os.environ["HOME"] = root
        os.chdir(root)
        asyncio.run(measure())
