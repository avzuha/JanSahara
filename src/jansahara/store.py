"""State (SQLite) + audit trail (append-only, hash-chained JSONL).

WHY SQLite: zero setup, so a stranger can run the project in minutes.
WHY a hash chain: every audit line includes a hash of the previous line, so
editing history afterwards is detectable (see AuditLog.verify).
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, data TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS approvals (
    token TEXT PRIMARY KEY, run_id TEXT, draft_id TEXT, draft_hash TEXT,
    source TEXT, status TEXT, created REAL);
CREATE TABLE IF NOT EXISTS idem (
    key TEXT PRIMARY KEY, status TEXT, reference TEXT, run_id TEXT);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- key/value (halt flag, session token, simulated date) ----
    def kv_get(self, k: str) -> Optional[str]:
        with self._conn() as c:
            r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
            return r["v"] if r else None

    def kv_set(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    # ---- runs ----
    def save_run(self, run: dict) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO runs(run_id,data,updated) VALUES(?,?,?) "
                "ON CONFLICT(run_id) DO UPDATE SET data=excluded.data, updated=excluded.updated",
                (run["run_id"], json.dumps(run, default=str), time.time()),
            )

    def load_run(self, run_id: str) -> Optional[dict]:
        with self._conn() as c:
            r = c.execute("SELECT data FROM runs WHERE run_id=?", (run_id,)).fetchone()
            return json.loads(r["data"]) if r else None

    def latest_run_id(self) -> Optional[str]:
        with self._conn() as c:
            r = c.execute("SELECT run_id FROM runs ORDER BY updated DESC LIMIT 1").fetchone()
            return r["run_id"] if r else None

    # ---- approvals: one-time tokens bound to an exact draft ----
    def add_approval(self, run_id: str, draft_id: str, draft_hash: str, source: str) -> str:
        token = secrets.token_hex(8)
        with self._conn() as c:
            c.execute(
                "INSERT INTO approvals VALUES(?,?,?,?,?,?,?)",
                (token, run_id, draft_id, draft_hash, source, "valid", time.time()),
            )
        return token

    def approval_valid(self, token: str, draft_id: str, draft_hash: str) -> bool:
        if not token:
            return False
        with self._conn() as c:
            r = c.execute(
                "SELECT 1 FROM approvals WHERE token=? AND draft_id=? AND draft_hash=? AND status='valid'",
                (token, draft_id, draft_hash),
            ).fetchone()
            return r is not None

    def consume_approval(self, token: str, draft_id: str, draft_hash: str) -> bool:
        with self._conn() as c:
            cur = c.execute(
                "UPDATE approvals SET status='used' WHERE token=? AND draft_id=? AND draft_hash=? AND status='valid'",
                (token, draft_id, draft_hash),
            )
            return cur.rowcount == 1

    def cancel_approvals(self) -> int:
        with self._conn() as c:
            cur = c.execute("UPDATE approvals SET status='cancelled' WHERE status='valid'")
            return cur.rowcount

    # ---- idempotency: never submit the same renewal twice ----
    def claim_idem(self, key: str, run_id: str) -> bool:
        with self._conn() as c:
            try:
                c.execute("INSERT INTO idem VALUES(?,?,?,?)", (key, "in_progress", "", run_id))
                return True
            except sqlite3.IntegrityError:
                return False

    def idem_exists(self, key: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM idem WHERE key=?", (key,)).fetchone() is not None

    def release_idem(self, key: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM idem WHERE key=? AND status='in_progress'", (key,))

    def finish_idem(self, key: str, reference: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE idem SET status='done', reference=? WHERE key=?", (reference, key))

    def reset_all(self) -> None:
        with self._conn() as c:
            for t in ("kv", "runs", "approvals", "idem"):
                c.execute(f"DELETE FROM {t}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditLog:
    """Append-only JSONL. Each line carries sha256(prev_hash + this record)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _last_hash(self) -> str:
        if not self.path.exists():
            return "GENESIS"
        last = ""
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last = line
        return json.loads(last)["hash"] if last else "GENESIS"

    @contextmanager
    def _lock(self):
        """Cross-process lock, so the dashboard and a background agent can both append without forking the hash chain."""
        lock = self.path.with_name(self.path.name + ".lock")
        start = time.time()
        while True:
            try:
                os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 10:  # stale lock from a crashed writer
                        lock.unlink()
                except OSError:
                    pass
                if time.time() - start > 15:
                    raise TimeoutError("audit log is locked")
                time.sleep(0.005)
        try:
            yield
        finally:
            try:
                lock.unlink()
            except OSError:
                pass

    def append(self, **fields: Any) -> dict:
        with self._lock():
            rec = {"ts": _now(), **fields}
            rec["prev_hash"] = self._last_hash()
            body = json.dumps(rec, sort_keys=True, default=str)
            rec["hash"] = hashlib.sha256(body.encode()).hexdigest()
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
            return rec

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]

    @staticmethod
    def verify(path: Path | str) -> tuple[bool, int, Optional[int]]:
        """Returns (ok, lines_checked, first_bad_line_number_or_None)."""
        prev = "GENESIS"
        n = 0
        p = Path(path)
        if not p.exists():
            return True, 0, None
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            rec = json.loads(line)
            claimed = rec.pop("hash", None)
            if rec.get("prev_hash") != prev:
                return False, n, i
            body = json.dumps(rec, sort_keys=True, default=str)
            if hashlib.sha256(body.encode()).hexdigest() != claimed:
                return False, n, i
            prev = claimed
            n += 1
        return True, n, None
