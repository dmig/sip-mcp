"""One supervisor process and one SQLite writer for local approvals."""

import asyncio
import json
import sqlite3
import time
from uuid import uuid4

TERMINAL = {"ended", "expired", "failed", "interrupted", "declined"}


class Calls:
    def __init__(self, settings):
        self.cfg = settings
        settings.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(settings.state / "calls.sqlite", timeout=1)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS calls(
          id TEXT PRIMARY KEY, owner TEXT, direction TEXT, number TEXT,
          brief TEXT, state TEXT, created INTEGER, channel TEXT, reason TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS one_call ON calls((1))
          WHERE state IN ('ready','connecting','dialing','ringing','active','ending');
        """)
        self.online = False
        self.wake = asyncio.Event()

    def get(self, cid):
        row = self.db.execute(
            "SELECT * FROM calls WHERE id=? AND owner=?", (cid, self.cfg.user)
        ).fetchone()
        if not row:
            raise ValueError("Unknown call")
        return dict(row)

    def status(self, cid):
        row = self.get(cid)
        return {k: row[k] for k in ("id", "direction", "state", "created", "reason")}

    def transition(self, cid, old, new, reason=None):
        with self.db:
            changed = self.db.execute(
                """UPDATE calls SET state=?, reason=?,
            brief=CASE WHEN ? THEN '' ELSE brief END,
            number=CASE WHEN ? THEN '' ELSE number END WHERE id=? AND state=?""",
                (new, reason, new in TERMINAL, new in TERMINAL, cid, old),
            ).rowcount
        if changed:
            self.wake.set()
        return bool(changed)

    def add(self, number, brief, channel=None):
        cid = uuid4().hex
        inbound = channel is not None
        with self.db:
            self.db.execute(
                "INSERT INTO calls VALUES(?,?,?,?,?,?,?,?,NULL)",
                (
                    cid,
                    self.cfg.user,
                    "inbound" if inbound else "outbound",
                    number,
                    brief,
                    "ringing" if inbound else "prepared",
                    int(time.time()),
                    channel or "phone-" + cid,
                ),
            )
        return cid

    def prepare(self, destination, objective, language, restrictions):
        if destination not in self.cfg.destinations:
            raise ValueError("Destination not allowed")
        if (
            not objective.strip()
            or not language.strip()
            or len(objective + language + restrictions) > 3000
        ):
            raise ValueError("Invalid call brief")
        brief = {
            "objective": objective,
            "language": language,
            "restrictions": restrictions,
        }
        cid = self.add(destination, json.dumps(brief))
        return dict(
            plan_id=cid,
            destination=destination,
            **brief,
            expires=self.get(cid)["created"] + 300,
        )

    def start(self, cid):
        row = self.get(cid)
        if row["direction"] != "outbound":
            raise ValueError("Expected outbound plan")
        if row["state"] == "prepared":
            if not self.online:
                raise ValueError("Live calling unavailable")
            self.transition(
                cid,
                "prepared",
                "expired"
                if time.time() >= row["created"] + 300
                else "awaiting_approval",
            )
        return self.status(cid)

    def approve(self, cid):
        row = self.get(cid)
        if (
            row["state"] != "awaiting_approval"
            or row["number"] not in self.cfg.destinations
            or time.time() >= row["created"] + 300
        ):
            raise ValueError("Approval unavailable")
        if not self.transition(cid, "awaiting_approval", "ready"):
            raise ValueError("Plan changed")

    def end(self, cid):
        # Approval runs in another process. Retry if it wins the transition.
        while True:
            row = self.get(cid)
            state = row["state"]
            if state in TERMINAL or state == "ending":
                break
            cancel = row["direction"] == "outbound" and state in (
                "prepared",
                "awaiting_approval",
                "ready",
            )
            if self.transition(cid, state, "ended" if cancel else "ending"):
                break
        return self.status(cid)

    def incoming(self):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT id,number AS caller_id,created FROM calls WHERE owner=? AND direction='inbound' AND state='ringing'",
                (self.cfg.user,),
            )
        ]

    def answer(self, cid):
        row = self.get(cid)
        if (
            row["direction"] != "inbound"
            or time.time() >= row["created"] + 25
            or not self.transition(cid, "ringing", "ready")
        ):
            raise ValueError("No ringing inbound call")
        return self.status(cid)

    def expire(self):
        with self.db:
            self.db.execute(
                "UPDATE calls SET state='expired',brief='',number='' WHERE state IN ('prepared','awaiting_approval') AND created<=?",
                (time.time() - 300,),
            )
            self.db.execute(
                "DELETE FROM calls WHERE state IN ('ended','failed','expired','interrupted','declined') AND created<?",
                (time.time() - 86400,),
            )
