"""Synthetic plans only. No provider, backend or OpenTofu execution."""
from dataclasses import asdict, dataclass
import json
import sqlite3
from hashlib import sha256


@dataclass(frozen=True)
class Context:
    repository_id: str
    revision: str
    run_attempt: str
    environment: str
    account: str
    region: str
    stack: str
    state_key: str
    state_version: str
    config_digest: str
    lock_digest: str
    artifact_digest: str
    executor: str

    @property
    def scope(self):
        return json.dumps([self.repository_id, self.environment, self.account, self.region, self.stack])


def validate_actions(context, actions):
    if not isinstance(actions, (list, tuple)) or not actions or any(
            action not in ("create", "update", "no-op") for action in actions):
        raise ValueError("unsupported plan")
    if not all(vars(context).values()) or context.environment not in ("sandbox", "prod"):
        raise ValueError("incomplete context")


class MockApproval:
    def __init__(self, context, saved_plan, actions, expires):
        validate_actions(context, actions)
        if not saved_plan:
            raise ValueError("missing saved plan")
        self.binding = (context, sha256(saved_plan).digest())
        self.expires = expires
        self.used = False

    def consume(self, context, saved_plan, now):
        if self.used or now >= self.expires or self.binding != (context, sha256(saved_plan).digest()):
            raise ValueError("stale or mismatched approval")
        self.used = True


def saved_plan(context, actions):
    return json.dumps({"binding": asdict(context), "actions": list(actions)},
                      sort_keys=True, separators=(",", ":")).encode()


class MockState:
    """SQLite serializes writers and remembers consumed approvals across connections."""
    def __init__(self, database):
        self.db = sqlite3.connect(database)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS stacks (
                key TEXT PRIMARY KEY, scope TEXT UNIQUE, serial INTEGER, applied TEXT
            );
            CREATE TABLE IF NOT EXISTS approvals (
                ticket TEXT PRIMARY KEY, digest TEXT UNIQUE, expires INTEGER, used INTEGER
            );
        """)

    def close(self):
        self.db.close()

    def _current(self, context):
        row = self.db.execute("SELECT scope, serial FROM stacks WHERE key=?",
                              (context.state_key,)).fetchone()
        if row != (context.scope, int(context.state_version)):
            raise ValueError("state drift or wrong stack")
        return row[1]

    def plan(self, context, actions):
        validate_actions(context, actions)
        if context.state_version == "0":
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO stacks VALUES (?,?,0,NULL)",
                                (context.state_key, context.scope))
        self._current(context)
        return saved_plan(context, actions)

    def approve(self, ticket, context, data, expires):
        actions = json.loads(data)["actions"]
        approval = MockApproval(context, data, actions, expires)
        if not ticket or data != saved_plan(context, actions):
            raise ValueError("submitted plan is not bound to the reviewed context")
        self._current(context)
        with self.db:
            inserted = self.db.execute("INSERT OR IGNORE INTO approvals VALUES (?,?,?,0)",
                                       (ticket, approval.binding[1].hex(), expires))
            if not inserted.rowcount:
                raise ValueError("duplicate ticket or plan")

    def apply(self, ticket, context, data, now):
        digest = sha256(data).hexdigest()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            serial = self._current(context)
            row = self.db.execute("SELECT digest, expires, used FROM approvals WHERE ticket=?",
                                  (ticket,)).fetchone()
            if not row or row[2] or row[0] != digest or now >= row[1]:
                raise ValueError("missing, stale or used approval")
            actions = json.loads(data)["actions"]
            if data != saved_plan(context, actions):
                raise ValueError("apply context changed")
            self.db.execute("UPDATE approvals SET used=1 WHERE ticket=?", (ticket,))
            self.db.execute("UPDATE stacks SET serial=serial+1, applied=? WHERE key=?",
                            (digest, context.state_key))
        return str(serial + 1)

    def verify(self, context, data):
        row = self.db.execute("SELECT scope, serial, applied FROM stacks WHERE key=?",
                              (context.state_key,)).fetchone()
        if row != (context.scope, int(context.state_version), sha256(data).hexdigest()):
            raise ValueError("unexpected applied plan")
