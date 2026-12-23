"""Read a workflow's tool activity without exposing raw arguments or file bodies."""
import sqlite3
from contextlib import closing

from pydantic import BaseModel, Field

from gcode.tools.base import Tool, ToolResult

from .store import encode


class WorkerLogQuery(BaseModel):
    ticket: str | None = None
    attempt: str | None = None
    offset: int = Field(default=0, ge=0)


class WorkerLog(Tool):
    name = "WorkerLog"
    description = ("List worker tickets and attempts, or pass ticket for its latest tool log. "
                   "Use attempt for a specific run and offset for the next page. "
                   "Activity is not acceptance evidence.")
    params_model = WorkerLogQuery
    is_concurrency_safe = True

    def __init__(self, runtime, snapshot):
        self.path = runtime / "tool-calls.sqlite3"
        self.runs = snapshot.get("worker_logs", [])
        self.progress = snapshot.get("worker_progress", {})

    def read(self, query):
        if query.ticket is None:
            return {"attempts": [
                {"ticket": r["ticket"], "attempt": r["attempt"], "actor": r["actor"]}
                for r in self.runs
            ]}
        run = next((r for r in reversed(self.runs) if r["ticket"] == query.ticket
                    and (query.attempt is None or r["attempt"] == query.attempt)), None)
        if not run or not self.path.is_file() or self.path.is_symlink():
            return {"error": "No matching worker log in this workflow"}
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute("""
                    SELECT created, tool_name, state, json_extract(result, '$.is_error') AS is_error,
                           json_extract(arguments_json, '$.file_path') AS file
                    FROM tool_calls WHERE scope=? ORDER BY rowid LIMIT 21 OFFSET ?
                """, (run["session"], query.offset)).fetchall()
        except sqlite3.Error:
            return {"error": "Worker log unavailable"}
        current = self.progress.get(query.ticket, {})
        events = []
        for row in rows[:20]:
            event = dict(row)
            if event["file"]:
                event["file"] = event["file"].removeprefix(run["workspace"] + "/")
            if event["file"] not in run["files"]:
                event.pop("file")
            events.append(event)
        return {"ticket": query.ticket, "attempt": run["attempt"], "actor": run["actor"],
                "status": current.get("status") if current.get("attempt") == run["attempt"] else "historical",
                "events": events, "next_offset": query.offset + 20 if len(rows) > 20 else None}

    async def execute(self, params):
        data = self.read(params)
        return ToolResult(output=encode(data), is_error="error" in data)
