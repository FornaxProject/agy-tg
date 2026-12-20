"""SQLite persistence mapping Telegram chats/topics to ACP sessions and history."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_SELECT_COLS = (
    "chat_id, thread_id, session_id, cwd, extra_dirs, model, effort, title, updated_at, mode, "
    "user_id, host_id"
)


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """Persisted state for one Telegram chat/topic binding or historical session."""

    chat_id: int
    thread_id: int
    session_id: str
    cwd: str
    extra_dirs: tuple[str, ...]
    model: str
    effort: str
    title: str
    updated_at: str
    mode: str = "project"
    user_id: int = 0
    host_id: str = "local"


@dataclass(frozen=True, slots=True)
class InFlightTurn:
    """Persisted status-card coordinates for an active turn so crashes/OOMs can recover cleanly."""

    chat_id: int
    thread_id: int
    message_id: int
    session_id: str
    host_id: str
    label: str
    locale: str
    started_at: str


class SessionStore:
    """Thin synchronous SQLite store (single-owner bot, WAL mode)."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(db_path.parent, 0o700)
        self._conn = sqlite3.connect(str(db_path))
        with contextlib.suppress(OSError):
            os.chmod(db_path, 0o600)
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                session_id TEXT NOT NULL,
                cwd TEXT NOT NULL,
                extra_dirs TEXT NOT NULL DEFAULT '[]',
                model TEXT NOT NULL,
                effort TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'project',
                user_id INTEGER NOT NULL DEFAULT 0,
                host_id TEXT NOT NULL DEFAULT 'local',
                PRIMARY KEY (chat_id, thread_id)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS session_history (
                session_id TEXT PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                cwd TEXT NOT NULL,
                extra_dirs TEXT NOT NULL DEFAULT '[]',
                model TEXT NOT NULL,
                effort TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'project',
                user_id INTEGER NOT NULL DEFAULT 0,
                host_id TEXT NOT NULL DEFAULT 'local'
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_hosts (
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                host_id TEXT NOT NULL DEFAULT 'local',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, thread_id)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS in_flight_turns (
                chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                session_id TEXT NOT NULL,
                host_id TEXT NOT NULL DEFAULT 'local',
                label TEXT NOT NULL DEFAULT '',
                locale TEXT NOT NULL DEFAULT 'en',
                started_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, thread_id, message_id)
            )
            """
        )
        self._ensure_column("sessions", "mode", "TEXT NOT NULL DEFAULT 'project'")
        self._ensure_column("session_history", "mode", "TEXT NOT NULL DEFAULT 'project'")
        self._ensure_column("sessions", "user_id", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("session_history", "user_id", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("sessions", "host_id", "TEXT NOT NULL DEFAULT 'local'")
        self._ensure_column("session_history", "host_id", "TEXT NOT NULL DEFAULT 'local'")
        self._ensure_column("sessions", "pinned_msg_id", "INTEGER")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_session_history_updated "
            "ON session_history (updated_at DESC)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_session_history_user "
            "ON session_history (user_id, updated_at DESC)"
        )
        self._conn.execute(
            f"INSERT OR IGNORE INTO session_history ({_SELECT_COLS}) "
            f"SELECT {_SELECT_COLS} FROM sessions"
        )
        self._conn.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        """Expose underlying SQLite connection for sibling stores sharing state.db."""
        return self._conn

    def _ensure_column(self, table: str, name: str, ddl: str) -> None:
        cols = {str(r[1]) for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if name not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def backfill_owner(self, owner_id: int) -> None:
        """Assign unowned legacy rows (user_id = 0) to the owner."""
        if owner_id <= 0:
            return
        self._conn.execute("UPDATE sessions SET user_id = ? WHERE user_id = 0", (owner_id,))
        self._conn.execute("UPDATE session_history SET user_id = ? WHERE user_id = 0", (owner_id,))
        self._conn.commit()

    def get_pinned_msg_id(self, chat_id: int, thread_id: int) -> int | None:
        """Return pinned status card message_id for (chat_id, thread_id), if any."""
        row = self._conn.execute(
            "SELECT pinned_msg_id FROM sessions WHERE chat_id = ? AND thread_id = ?",
            (chat_id, thread_id),
        ).fetchone()
        if row is None or row[0] is None:
            return None
        return int(str(row[0]))

    def set_pinned_msg_id(self, chat_id: int, thread_id: int, msg_id: int | None) -> None:
        """Store or clear pinned status card message_id for an active topic binding."""
        self._conn.execute(
            "UPDATE sessions SET pinned_msg_id = ? WHERE chat_id = ? AND thread_id = ?",
            (msg_id, chat_id, thread_id),
        )
        self._conn.commit()

    def get_chat_host(self, chat_id: int, thread_id: int) -> str | None:
        """Return persisted default execution host_id for (chat_id, thread_id), if set."""
        row = self._conn.execute(
            "SELECT host_id FROM chat_hosts WHERE chat_id = ? AND thread_id = ?",
            (chat_id, thread_id),
        ).fetchone()
        if row is None or not row[0]:
            return None
        return str(row[0])

    def set_chat_host(self, chat_id: int, thread_id: int, host_id: str) -> None:
        """Persist default execution host_id for new sessions in (chat_id, thread_id)."""
        now = datetime.now(UTC).isoformat()
        self._conn.execute(
            """
            INSERT INTO chat_hosts (chat_id, thread_id, host_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                host_id = excluded.host_id,
                updated_at = excluded.updated_at
            """,
            (chat_id, thread_id, host_id, now),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def get(self, chat_id: int, thread_id: int) -> SessionRecord | None:
        row = self._conn.execute(
            f"SELECT {_SELECT_COLS} FROM sessions WHERE chat_id = ? AND thread_id = ?",
            (chat_id, thread_id),
        ).fetchone()
        return self._to_record(row) if row else None

    def is_session_bound_elsewhere(
        self, session_id: str, *, exclude_chat_id: int, exclude_thread_id: int
    ) -> bool:
        """Return True if session_id is currently bound to any other chat/topic."""
        row = self._conn.execute(
            "SELECT 1 FROM sessions WHERE session_id = ? "
            "AND NOT (chat_id = ? AND thread_id = ?) LIMIT 1",
            (session_id, exclude_chat_id, exclude_thread_id),
        ).fetchone()
        return row is not None

    def get_by_session_id(
        self,
        session_id_or_prefix: str,
        *,
        user_id: int | None = None,
        include_legacy_unowned: bool = False,
        exact_only: bool = False,
    ) -> SessionRecord | None:
        """Look up a historical session by exact session_id or unique prefix, scoped by user_id."""
        if not session_id_or_prefix:
            return None
        if user_id is not None and include_legacy_unowned:
            user_clause = " AND user_id IN (?, 0)"
        elif user_id is not None:
            user_clause = " AND user_id = ?"
        else:
            user_clause = ""
        exact_params: tuple[object, ...] = (
            (session_id_or_prefix, user_id) if user_id is not None else (session_id_or_prefix,)
        )
        row = self._conn.execute(
            f"SELECT {_SELECT_COLS} FROM session_history WHERE session_id = ?{user_clause}",
            exact_params,
        ).fetchone()
        if row is not None or exact_only:
            return self._to_record(row) if row is not None else None
        escaped = session_id_or_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_params: tuple[object, ...] = (
            (f"{escaped}%", user_id) if user_id is not None else (f"{escaped}%",)
        )
        row = self._conn.execute(
            f"SELECT {_SELECT_COLS} FROM session_history "
            f"WHERE session_id LIKE ? ESCAPE '\\'{user_clause} ORDER BY updated_at DESC LIMIT 1",
            like_params,
        ).fetchone()
        return self._to_record(row) if row else None

    def upsert(
        self,
        *,
        chat_id: int,
        thread_id: int,
        session_id: str,
        cwd: str,
        extra_dirs: tuple[str, ...],
        model: str,
        effort: str,
        title: str = "",
        mode: str = "project",
        user_id: int = 0,
        host_id: str = "local",
    ) -> SessionRecord:
        now = datetime.now(UTC).isoformat()
        dirs_json = json.dumps(list(extra_dirs))
        eff_host = host_id or "local"
        params = (
            chat_id,
            thread_id,
            session_id,
            cwd,
            dirs_json,
            model,
            effort,
            title,
            now,
            mode,
            user_id,
            eff_host,
        )
        self._conn.execute(
            f"""
            INSERT INTO sessions ({_SELECT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                session_id = excluded.session_id,
                cwd = excluded.cwd,
                extra_dirs = excluded.extra_dirs,
                model = excluded.model,
                effort = excluded.effort,
                title = CASE
                    WHEN excluded.title != '' THEN excluded.title
                    WHEN excluded.session_id = sessions.session_id THEN sessions.title
                    ELSE ''
                END,
                updated_at = excluded.updated_at,
                mode = excluded.mode,
                user_id = CASE
                    WHEN excluded.user_id != 0 THEN excluded.user_id
                    WHEN excluded.session_id = sessions.session_id THEN sessions.user_id
                    ELSE 0
                END,
                host_id = excluded.host_id
            """,
            params,
        )
        self._conn.execute(
            f"""
            INSERT INTO session_history ({_SELECT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                chat_id = excluded.chat_id,
                thread_id = excluded.thread_id,
                cwd = excluded.cwd,
                extra_dirs = excluded.extra_dirs,
                model = excluded.model,
                effort = excluded.effort,
                title = CASE
                    WHEN excluded.title != '' THEN excluded.title ELSE session_history.title
                END,
                updated_at = excluded.updated_at,
                mode = excluded.mode,
                user_id = CASE
                    WHEN excluded.user_id != 0 THEN excluded.user_id ELSE session_history.user_id
                END,
                host_id = excluded.host_id
            """,
            params,
        )
        self._conn.commit()
        self.prune_history(user_id=user_id)
        rec = self.get(chat_id, thread_id)
        assert rec is not None
        return rec

    def prune_history(self, *, user_id: int | None = None, max_per_user: int = 500) -> int:
        """Keep at most `max_per_user` newest non-active history rows per user."""
        limit = max(1, max_per_user)
        if user_id is not None:
            cur = self._conn.execute(
                """
                DELETE FROM session_history
                WHERE user_id = ?
                  AND session_id NOT IN (SELECT session_id FROM sessions)
                  AND session_id NOT IN (
                      SELECT session_id FROM session_history
                      WHERE user_id = ?
                      ORDER BY updated_at DESC
                      LIMIT ?
                  )
                """,
                (user_id, user_id, limit),
            )
            deleted = max(0, cur.rowcount)
            if deleted:
                self._conn.commit()
            return deleted
        total = 0
        uids = [
            int(r[0])
            for r in self._conn.execute("SELECT DISTINCT user_id FROM session_history").fetchall()
        ]
        for uid in uids:
            total += self.prune_history(user_id=uid, max_per_user=limit)
        return total

    def delete(self, chat_id: int, thread_id: int, *, drop_history: bool = True) -> None:
        rec = self.get(chat_id, thread_id)
        self._conn.execute(
            "DELETE FROM sessions WHERE chat_id = ? AND thread_id = ?",
            (chat_id, thread_id),
        )
        if drop_history and rec is not None:
            self._conn.execute(
                "DELETE FROM session_history WHERE session_id = ?",
                (rec.session_id,),
            )
        self._conn.commit()

    def delete_active_for_user(self, user_id: int) -> list[SessionRecord]:
        """Remove all active topic bindings owned by user_id and return them."""
        rows = self._conn.execute(
            f"SELECT {_SELECT_COLS} FROM sessions WHERE user_id = ?", (user_id,)
        ).fetchall()
        records = [self._to_record(r) for r in rows]
        if records:
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._conn.commit()
        return records

    def list_recent(
        self,
        limit: int = 15,
        *,
        user_id: int | None = None,
        include_legacy_unowned: bool = False,
    ) -> list[SessionRecord]:
        if user_id is not None and include_legacy_unowned:
            rows = self._conn.execute(
                f"SELECT {_SELECT_COLS} FROM session_history "
                "WHERE user_id IN (?, 0) ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        elif user_id is not None:
            rows = self._conn.execute(
                f"SELECT {_SELECT_COLS} FROM session_history "
                "WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                f"SELECT {_SELECT_COLS} FROM session_history ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._to_record(r) for r in rows]

    def record_in_flight(
        self,
        *,
        chat_id: int,
        thread_id: int,
        message_id: int,
        session_id: str,
        host_id: str = "local",
        label: str = "",
        locale: str = "en",
    ) -> None:
        """Persist an active turn's status message for crash/restart recovery."""
        now = datetime.now(UTC).isoformat(timespec="seconds")
        self._conn.execute(
            """
            INSERT INTO in_flight_turns
                (chat_id, thread_id, message_id, session_id, host_id, label, locale, started_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id, message_id) DO UPDATE SET
                session_id=excluded.session_id,
                host_id=excluded.host_id,
                label=excluded.label,
                locale=excluded.locale,
                started_at=excluded.started_at
            """,
            (chat_id, thread_id, message_id, session_id, host_id, label, locale, now),
        )
        self._conn.commit()

    def clear_in_flight(self, chat_id: int, thread_id: int, message_id: int) -> None:
        """Remove a completed/cancelled turn from `in_flight_turns`."""
        self._conn.execute(
            "DELETE FROM in_flight_turns WHERE chat_id = ? AND thread_id = ? AND message_id = ?",
            (chat_id, thread_id, message_id),
        )
        self._conn.commit()

    def pop_all_in_flight(self) -> list[InFlightTurn]:
        """Atomically fetch and clear all stale in-flight turns left from a prior crash/restart."""
        rows = self._conn.execute(
            "SELECT chat_id, thread_id, message_id, session_id, host_id, label, locale, started_at "
            "FROM in_flight_turns ORDER BY started_at ASC"
        ).fetchall()
        items = [
            InFlightTurn(
                chat_id=int(r[0]),
                thread_id=int(r[1]),
                message_id=int(r[2]),
                session_id=str(r[3]),
                host_id=str(r[4]),
                label=str(r[5]),
                locale=str(r[6]),
                started_at=str(r[7]),
            )
            for r in rows
        ]
        if items:
            self._conn.execute("DELETE FROM in_flight_turns")
            self._conn.commit()
        return items

    @staticmethod
    def _to_record(row: tuple[object, ...]) -> SessionRecord:
        raw_dirs = json.loads(str(row[4]))
        dirs = tuple(str(d) for d in raw_dirs) if isinstance(raw_dirs, list) else ()
        return SessionRecord(
            chat_id=int(str(row[0])),
            thread_id=int(str(row[1])),
            session_id=str(row[2]),
            cwd=str(row[3]),
            extra_dirs=dirs,
            model=str(row[5]),
            effort=str(row[6]),
            title=str(row[7]),
            updated_at=str(row[8]),
            mode=str(row[9]) if len(row) > 9 else "project",
            user_id=int(str(row[10])) if len(row) > 10 else 0,
            host_id=str(row[11]) if len(row) > 11 and row[11] else "local",
        )
