from __future__ import annotations

import json
import time
import uuid

from gcode.runtime.store import ConflictError, RunStore

NEXT = {
    "REQUIREMENTS": {"PLAN"},
    "PLAN": {"IMPLEMENT"},
    "IMPLEMENT": {"TEST", "REWORK"},
    "TEST": {"REVIEW", "REWORK"},
    "REVIEW": {"INTEGRATE", "REWORK"},
    "REWORK": {"IMPLEMENT"},
    "INTEGRATE": {"DELIVERY_GATE", "REWORK"},
    "DELIVERY_GATE": {"AWAITING_APPROVAL", "COMPLETED", "REWORK"},
    "AWAITING_APPROVAL": {"COMPLETED", "REWORK"},
}
TERMINAL = {"COMPLETED", "CANCELLED"}
HOLD = {"PAUSED", "BLOCKED"}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


class WorkflowStore:
    def __init__(self, path):
        self.runtime = RunStore(path)
        with self.runtime.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workflow_runs(
                    id TEXT PRIMARY KEY, stage TEXT NOT NULL,
                    version INTEGER NOT NULL, snapshot TEXT NOT NULL,
                    control TEXT, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL, version INTEGER NOT NULL,
                    event TEXT NOT NULL, created REAL NOT NULL,
                    UNIQUE (workflow_id, version)
                );
            """)

    def _row(self, db, workflow_id):
        row = db.execute("SELECT * FROM workflow_runs WHERE id=?", (workflow_id,)).fetchone()
        if not row:
            raise ValueError("workflow ID not found in this repository")
        return {**dict(row), "snapshot": json.loads(row["snapshot"])}

    def create(self, snapshot):
        workflow_id = uuid.uuid4().hex
        with self.runtime.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("INSERT INTO workflow_runs VALUES (?, 'REQUIREMENTS', 0, ?, NULL, ?)",
                       (workflow_id, encode(snapshot), now))
            self._event(db, workflow_id, 0, None, "REQUIREMENTS", "operator", "created", None, [])
            db.commit()
        return self.get(workflow_id)

    def get(self, workflow_id):
        with self.runtime.connect() as db:
            return self._row(db, workflow_id)

    def events(self, workflow_id):
        with self.runtime.connect() as db:
            return [
                {**json.loads(row["event"]), "version": row["version"], "time": row["created"]}
                for row in db.execute("SELECT * FROM workflow_events WHERE workflow_id=? ORDER BY version", (workflow_id,))
            ]

    @staticmethod
    def _event(db, workflow_id, version, prior, target, actor, reason, attempt, evidence):
        event = dict(source=prior, target=target, actor=actor, reason=reason,
                     attempt=attempt, evidence=evidence)
        db.execute("INSERT INTO workflow_events(workflow_id,version,event,created) VALUES (?,?,?,?)",
                   (workflow_id, version, encode(event), time.time()))

    def change(self, row, target, reason, *, actor="harness", snapshot=None,
               evidence=(), observe_control=False, clear_control=False):
        data = snapshot if snapshot is not None else row["snapshot"]
        with self.runtime.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._row(db, row["id"])
            if current["version"] != row["version"]:
                raise ConflictError("workflow state changed")
            source = current["stage"]
            if observe_control and current["control"]:
                raise ConflictError("workflow control requested")
            if clear_control and current["control"] in {"pause", "cancel"}:
                target = "CANCELLED" if current["control"] == "cancel" else "PAUSED"
                reason = f"operator requested {current['control']}"
                actor = "operator"
                data = {**data, "active": data.get("active") or current["snapshot"].get("active"),
                        "reason": reason}
            allowed = NEXT.get(source, set())
            if source not in TERMINAL:
                allowed = allowed | HOLD | {"CANCELLED", source}
            if source in HOLD and actor == "operator":
                allowed = allowed | {current["snapshot"].get("held_stage")}
            if actor == "operator" and source not in TERMINAL:
                allowed = allowed | {"REQUIREMENTS"}
            if target not in allowed:
                raise ValueError(f"illegal workflow transition {source} -> {target}")
            if target in {"COMPLETED", "AWAITING_APPROVAL"} and time.time() >= data["deadline"]:
                raise TimeoutError("workflow timed out before final status commit")
            if target in HOLD and source not in HOLD:
                data = {**data, "held_stage": source}
            version = row["version"] + 1
            db.execute("UPDATE workflow_runs SET stage=?,version=?,snapshot=?,updated=?,control=? WHERE id=?",
                       (target, version, encode(data), time.time(),
                        None if clear_control else current["control"], row["id"]))
            self._event(db, row["id"], version, source, target, actor, reason,
                        data.get("active") or current["snapshot"].get("active"), list(evidence))
            db.commit()
        return self.get(row["id"])

    def control(self, workflow_id, action):
        if action not in {"pause", "cancel"}:
            raise ValueError("unknown workflow control")
        with self.runtime.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, workflow_id)
            if row["stage"] in TERMINAL:
                return row
            action = "cancel" if row["control"] == "cancel" else action
            db.execute("UPDATE workflow_runs SET control=? WHERE id=?", (action, workflow_id))
            db.commit()
        return self.get(workflow_id)
