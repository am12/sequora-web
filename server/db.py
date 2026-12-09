"""SQLite storage for accounts, sessions, runs, run events and spend.

One connection, serialized by a lock, called from worker threads (see
``Store.call``). SQLite in WAL mode comfortably handles a demo's traffic; the
queries are plain SQL so moving to Postgres for a multi-host deployment means
swapping this module only.

Money is tracked per user as ``spent_usd`` (settled) plus ``held_usd``
(reserved by runs in flight). A run may start only if its hold fits under the
user's limit, and the check-and-reserve is a single UPDATE, so two requests
cannot both pass it.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    email         TEXT UNIQUE NOT NULL,
    created_at    REAL NOT NULL,
    last_seen_at  REAL,
    limit_usd     REAL,                       -- NULL: the configured default
    spent_usd     REAL NOT NULL DEFAULT 0,
    held_usd      REAL NOT NULL DEFAULT 0,
    disabled      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS login_codes (
    id          INTEGER PRIMARY KEY,
    email       TEXT NOT NULL,
    code_hash   TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    used        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS login_codes_email ON login_codes(email, created_at);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    created_at    REAL NOT NULL,
    started_at    REAL,
    finished_at   REAL,
    status        TEXT NOT NULL,              -- queued running done failed cancelled interrupted
    model         TEXT NOT NULL,
    seq_type      TEXT NOT NULL,
    seq_length    INTEGER NOT NULL,
    sequence      TEXT NOT NULL,
    question      TEXT NOT NULL,
    title         TEXT NOT NULL,
    hold_usd      REAL NOT NULL,
    est_cost_usd  REAL NOT NULL DEFAULT 0,
    cost_usd      REAL,
    n_tools       INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    result_json   TEXT
);
CREATE INDEX IF NOT EXISTS runs_user ON runs(user_id, created_at);
CREATE INDEX IF NOT EXISTS runs_status ON runs(status);
CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at);
CREATE TABLE IF NOT EXISTS run_events (
    run_id  TEXT NOT NULL,
    seq     INTEGER NOT NULL,
    ts      REAL NOT NULL,
    data    TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS spend_log (
    id       INTEGER PRIMARY KEY,
    user_id  INTEGER NOT NULL,
    run_id   TEXT,
    usd      REAL NOT NULL,
    at       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS spend_log_at ON spend_log(at);
CREATE TABLE IF NOT EXISTS rate_events (
    key  TEXT NOT NULL,
    at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_events_key ON rate_events(key, at);
CREATE TABLE IF NOT EXISTS traffic_daily (
    day   INTEGER NOT NULL,
    path  TEXT NOT NULL,
    views INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, path)
);
CREATE TABLE IF NOT EXISTS site_metadata (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

ACTIVE = ("queued", "running")


def utc_day_start(now: float | None = None) -> float:
    now = time.time() if now is None else now
    return now - (now % 86400)


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._db.execute(
            "INSERT OR IGNORE INTO site_metadata(key, value) VALUES ('traffic_started_at', ?)",
            (str(time.time()),),
        )
        self._lock = threading.Lock()

    async def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a store method off the event loop."""
        return await asyncio.to_thread(fn, *args, **kwargs)

    def _tx(self):
        return _Tx(self._db, self._lock)

    # ── users and sessions ───────────────────────────────────────────────

    def user_by_email(self, email: str):
        with self._lock:
            return self._db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()

    def user(self, user_id: int):
        with self._lock:
            return self._db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()

    def create_user(self, email: str):
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO users(email, created_at) VALUES (?, ?)", (email, time.time()))
            return db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()

    def users_created_since(self, since: float) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM users WHERE created_at>=?", (since,)).fetchone()[0]

    def add_code(self, email: str, code_hash: str, ttl_s: int) -> None:
        now = time.time()
        with self._tx() as db:
            db.execute("UPDATE login_codes SET used=1 WHERE email=? AND used=0", (email,))
            db.execute(
                "INSERT INTO login_codes(email, code_hash, created_at, expires_at) VALUES (?,?,?,?)",
                (email, code_hash, now, now + ttl_s),
            )

    def discard_code(self, email: str, code_hash: str) -> None:
        """Invalidate only the code whose delivery failed, leaving concurrent requests alone."""
        with self._tx() as db:
            db.execute("UPDATE login_codes SET used=1 WHERE email=? AND code_hash=?", (email, code_hash))

    def consume_code(self, email: str, code_hash: str, max_attempts: int) -> str:
        """'ok', 'wrong', or 'expired' (no live code, or too many attempts)."""
        now = time.time()
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM login_codes WHERE email=? AND used=0 AND expires_at>? ORDER BY created_at DESC LIMIT 1",
                (email, now),
            ).fetchone()
            if row is None or row["attempts"] >= max_attempts:
                return "expired"
            if row["code_hash"] != code_hash:
                db.execute("UPDATE login_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
                return "wrong"
            db.execute("UPDATE login_codes SET used=1 WHERE id=?", (row["id"],))
            return "ok"

    def add_session(self, token_hash: str, user_id: int, ttl_s: int) -> None:
        now = time.time()
        with self._tx() as db:
            db.execute("DELETE FROM sessions WHERE expires_at<?", (now,))
            db.execute(
                "INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                (token_hash, user_id, now, now + ttl_s),
            )

    def session_user(self, token_hash: str):
        now = time.time()
        with self._tx() as db:
            row = db.execute(
                "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.expires_at>? AND u.disabled=0",
                (token_hash, now),
            ).fetchone()
            if row is not None and (row["last_seen_at"] or 0) < now - 300:
                db.execute("UPDATE users SET last_seen_at=? WHERE id=?", (now, row["id"]))
            return row

    def delete_session(self, token_hash: str) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    # ── rate limiting ────────────────────────────────────────────────────

    def hit(self, key: str, window_s: int, limit: int) -> bool:
        """Record one event under ``key``; False if that exceeds ``limit`` per window."""
        now = time.time()
        with self._tx() as db:
            db.execute("DELETE FROM rate_events WHERE at<?", (now - 86400,))
            n = db.execute("SELECT COUNT(*) FROM rate_events WHERE key=? AND at>=?", (key, now - window_s)).fetchone()[0]
            if n >= limit:
                return False
            db.execute("INSERT INTO rate_events(key, at) VALUES (?, ?)", (key, now))
            return True

    # ── money ────────────────────────────────────────────────────────────

    def global_spend_since(self, since: float) -> float:
        with self._lock:
            spent = self._db.execute("SELECT COALESCE(SUM(usd),0) FROM spend_log WHERE at>=?", (since,)).fetchone()[0]
            held = self._db.execute(
                "SELECT COALESCE(SUM(hold_usd),0) FROM runs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            return float(spent) + float(held)

    def global_spend_total(self) -> float:
        """Everything ever charged plus what runs in flight have reserved."""
        return self.global_spend_since(0.0)

    def create_run(self, run: dict, default_limit: float) -> str:
        """Insert a queued run and reserve its hold. Returns 'ok', 'busy' or 'funds'."""
        with self._tx() as db:
            busy = db.execute(
                "SELECT 1 FROM runs WHERE user_id=? AND status IN ('queued','running')", (run["user_id"],)
            ).fetchone()
            if busy:
                return "busy"
            cur = db.execute(
                "UPDATE users SET held_usd=held_usd+? "
                "WHERE id=? AND spent_usd+held_usd+? <= COALESCE(limit_usd, ?)+1e-9",
                (run["hold_usd"], run["user_id"], run["hold_usd"], default_limit),
            )
            if cur.rowcount != 1:
                return "funds"
            cols = ", ".join(run)
            marks = ", ".join("?" for _ in run)
            db.execute(f"INSERT INTO runs({cols}) VALUES ({marks})", tuple(run.values()))
            return "ok"

    def settle_run(self, run_id: str, status: str, charge: float, **fields: Any) -> None:
        """Finish a run: release its hold and charge what it actually spent."""
        with self._tx() as db:
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None or run["status"] not in ACTIVE:
                return
            charge = max(0.0, float(charge))
            db.execute(
                "UPDATE users SET held_usd=MAX(0, held_usd-?), spent_usd=spent_usd+? WHERE id=?",
                (run["hold_usd"], charge, run["user_id"]),
            )
            if charge > 0:
                db.execute(
                    "INSERT INTO spend_log(user_id, run_id, usd, at) VALUES (?,?,?,?)",
                    (run["user_id"], run_id, charge, time.time()),
                )
            sets = {"status": status, "cost_usd": charge, "finished_at": time.time(), **fields}
            db.execute(
                f"UPDATE runs SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",
                (*sets.values(), run_id),
            )

    def recover_interrupted(self) -> int:
        """At startup: settle runs left in flight by a crash or restart at their last estimate."""
        with self._lock:
            ids = [r["id"] for r in self._db.execute(
                "SELECT id FROM runs WHERE status IN ('queued','running')").fetchall()]
        for run_id in ids:
            with self._lock:
                est = self._db.execute("SELECT est_cost_usd FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            self.settle_run(run_id, "interrupted", est, error="The server restarted while this analysis was running.")
        return len(ids)

    # ── runs ─────────────────────────────────────────────────────────────

    def update_run(self, run_id: str, **fields: Any) -> None:
        with self._tx() as db:
            db.execute(
                f"UPDATE runs SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                (*fields.values(), run_id),
            )

    def run(self, run_id: str):
        with self._lock:
            return self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()

    def runs_for_user(self, user_id: int, limit: int = 50):
        with self._lock:
            return self._db.execute(
                "SELECT id, created_at, finished_at, status, model, seq_type, seq_length, title, "
                "cost_usd, est_cost_usd, n_tools FROM runs WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()

    def add_event(self, run_id: str, seq: int, data: dict) -> None:
        with self._tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO run_events(run_id, seq, ts, data) VALUES (?,?,?,?)",
                (run_id, seq, time.time(), json.dumps(data, separators=(",", ":"))),
            )

    def events(self, run_id: str, after: int = 0):
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, data FROM run_events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, after)
            ).fetchall()
        return [(r["seq"], json.loads(r["data"])) for r in rows]

    # ── admin ────────────────────────────────────────────────────────────

    def record_page_view(self, path: str) -> None:
        """Count public HTML GETs only; never retain IPs, cookies or query strings."""
        if path not in ("/", "/app"):
            return
        with self._tx() as db:
            db.execute(
                "INSERT INTO traffic_daily(day, path, views) VALUES (?, ?, 1) "
                "ON CONFLICT(day, path) DO UPDATE SET views=views+1",
                (int(utc_day_start()), path),
            )

    def admin_overview(self, days: int = 30, user_offset: int = 0, query_offset: int = 0):
        now = time.time()
        since = int(utc_day_start(now)) - (days - 1) * 86400
        limit = 50
        with self._lock:
            users = self._db.execute(
                "SELECT u.id, u.email, u.created_at, u.last_seen_at, u.limit_usd, u.spent_usd, u.held_usd, "
                "u.disabled, (SELECT COUNT(*) FROM runs r WHERE r.user_id=u.id) AS n_runs "
                "FROM users u ORDER BY u.created_at DESC, u.id DESC LIMIT ? OFFSET ?",
                (limit, user_offset),
            ).fetchall()
            accounts = self._db.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(created_at>=?),0) AS new, "
                "COALESCE(SUM(disabled),0) AS disabled FROM users", (since,)
            ).fetchone()
            totals = self._db.execute(
                "SELECT COUNT(*) AS runs, COALESCE(SUM(cost_usd),0) AS spent FROM runs"
            ).fetchone()
            period = self._db.execute(
                "SELECT COUNT(*) AS queries, COUNT(DISTINCT user_id) AS querying_users "
                "FROM runs WHERE created_at>=?", (since,)
            ).fetchone()
            by_status = self._db.execute(
                "SELECT status, COUNT(*) AS n FROM runs WHERE created_at>=? GROUP BY status", (since,)
            ).fetchall()
            queries = self._db.execute(
                "SELECT r.id, u.email, r.created_at, r.title, r.question, r.status, r.seq_type, "
                "r.seq_length, r.n_tools, r.cost_usd, r.est_cost_usd "
                "FROM runs r JOIN users u ON u.id=r.user_id WHERE r.created_at>=? "
                "ORDER BY r.created_at DESC, r.id DESC LIMIT ? OFFSET ?", (since, limit, query_offset)
            ).fetchall()
            traffic = self._db.execute(
                "SELECT path, SUM(views) AS views FROM traffic_daily WHERE day>=? GROUP BY path ORDER BY views DESC",
                (since,),
            ).fetchall()
            traffic_total = self._db.execute("SELECT COALESCE(SUM(views),0) FROM traffic_daily").fetchone()[0]
            traffic_start = float(self._db.execute(
                "SELECT value FROM site_metadata WHERE key='traffic_started_at'"
            ).fetchone()[0])
            daily_views = dict(self._db.execute(
                "SELECT day, SUM(views) FROM traffic_daily WHERE day>=? GROUP BY day", (since,)
            ).fetchall())
            daily_queries = dict(self._db.execute(
                "SELECT CAST(created_at / 86400 AS INTEGER)*86400 AS day, COUNT(*) "
                "FROM runs WHERE created_at>=? GROUP BY day", (since,)
            ).fetchall())
            daily_users = dict(self._db.execute(
                "SELECT CAST(created_at / 86400 AS INTEGER)*86400 AS day, COUNT(*) "
                "FROM users WHERE created_at>=? GROUP BY day", (since,)
            ).fetchall())
        return {
            "generated_at": now,
            "users": [dict(u) for u in users],
            "users_summary": dict(accounts),
            "runs": {"total": totals["runs"], "spent_usd": totals["spent"],
                     "by_status": {s["status"]: s["n"] for s in by_status}},
            "period": {"days": days, "since": since, **dict(period)},
            "queries": [dict(q) for q in queries],
            "pagination": {"limit": limit, "user_offset": user_offset, "query_offset": query_offset},
            "traffic": {"started_at": traffic_start, "total_views": traffic_total,
                        "period_views": sum(r["views"] for r in traffic), "by_path": [dict(r) for r in traffic]},
            "daily": [{"date": time.strftime("%Y-%m-%d", time.gmtime(day)),
                       "page_views": daily_views.get(day, 0) if day + 86400 > traffic_start else None,
                       "queries": daily_queries.get(day, 0), "new_users": daily_users.get(day, 0)}
                      for day in range(since, since + days * 86400, 86400)],
        }

    def set_user(self, user_id: int, **fields: Any) -> None:
        self.update_table("users", user_id, fields)

    def update_table(self, table: str, row_id: int, fields: dict) -> None:
        with self._tx() as db:
            db.execute(f"UPDATE {table} SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                       (*fields.values(), row_id))


class _Tx:
    """``with store._tx() as db:`` holds the lock and wraps the block in one transaction."""

    def __init__(self, db: sqlite3.Connection, lock: threading.Lock):
        self.db, self.lock = db, lock

    def __enter__(self) -> sqlite3.Connection:
        self.lock.acquire()
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.db.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.lock.release()
