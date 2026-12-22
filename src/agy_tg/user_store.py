"""SQLite persistence for RBAC users and single-use invite tokens."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

_USER_COLS = (
    "user_id, role, username, display_name, assigned_model, assigned_effort, "
    "limit_5h_pct, limit_weekly_pct, created_at, approved_by, last_knock_at, sandbox_shell, locale"
)


@dataclass(frozen=True, slots=True)
class UserRecord:
    """Authorized, pending, or banned Telegram user with admin-enforced model and quota caps."""

    user_id: int
    role: str
    username: str
    display_name: str
    assigned_model: str
    assigned_effort: str
    limit_5h_pct: float
    limit_weekly_pct: float
    created_at: str
    approved_by: int | None = None
    last_knock_at: str = ""
    sandbox_shell: bool | None = None
    locale: str | None = None


@dataclass(frozen=True, slots=True)
class InviteRecord:
    """Single-use SHA-256 hashed invite token record."""

    token_hash: str
    role: str
    expires_at: str
    used_by: int | None = None
    used_at: str | None = None


class UserStore:
    """Manages users, invite_tokens, and user_quota_usage schema on the shared SQLite conn."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                role TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                display_name TEXT NOT NULL DEFAULT '',
                assigned_model TEXT NOT NULL DEFAULT '',
                assigned_effort TEXT NOT NULL DEFAULT '',
                limit_5h_pct REAL NOT NULL DEFAULT 10.0,
                limit_weekly_pct REAL NOT NULL DEFAULT 10.0,
                created_at TEXT NOT NULL,
                approved_by INTEGER,
                last_knock_at TEXT NOT NULL DEFAULT '',
                sandbox_shell INTEGER,
                locale TEXT
            )
            """
        )
        cols = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(users)").fetchall()}
        if "sandbox_shell" not in cols:
            self._conn.execute("ALTER TABLE users ADD COLUMN sandbox_shell INTEGER")
        if "locale" not in cols:
            self._conn.execute("ALTER TABLE users ADD COLUMN locale TEXT")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS invite_tokens (
                token_hash TEXT PRIMARY KEY,
                role TEXT NOT NULL DEFAULT 'guest',
                expires_at TEXT NOT NULL,
                used_by INTEGER,
                used_at TEXT
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_quota_usage (
                user_id INTEGER NOT NULL,
                bucket_id TEXT NOT NULL,
                window_reset_at TEXT NOT NULL,
                used_fraction REAL NOT NULL DEFAULT 0.0,
                turns_count INTEGER NOT NULL DEFAULT 0,
                tokens_used INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, bucket_id)
            )
            """
        )
        self._conn.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        """Expose underlying SQLite connection for quota usage queries."""
        return self._conn

    def get_user(self, user_id: int) -> UserRecord | None:
        row = self._conn.execute(
            f"SELECT {_USER_COLS} FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return self._to_user(row) if row else None

    def get_owner(self) -> UserRecord | None:
        row = self._conn.execute(
            f"SELECT {_USER_COLS} FROM users WHERE role = 'owner' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
        return self._to_user(row) if row else None

    def list_users(self) -> list[UserRecord]:
        rows = self._conn.execute(
            f"SELECT {_USER_COLS} FROM users "
            "ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'guest' THEN 1 "
            "WHEN 'pending' THEN 2 ELSE 3 END, created_at ASC"
        ).fetchall()
        return [self._to_user(r) for r in rows]

    def upsert_user(
        self,
        *,
        user_id: int,
        role: str,
        username: str = "",
        display_name: str = "",
        assigned_model: str = "",
        assigned_effort: str = "",
        limit_5h_pct: float = 10.0,
        limit_weekly_pct: float = 10.0,
        approved_by: int | None = None,
        last_knock_at: str = "",
        sandbox_shell: bool | None = None,
        locale: str | None = None,
    ) -> UserRecord:
        now = datetime.now(UTC).isoformat()
        raw_sh = None if sandbox_shell is None else (1 if sandbox_shell else 0)
        self._conn.execute(
            f"""
            INSERT INTO users ({_USER_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                role = excluded.role,
                username = COALESCE(NULLIF(excluded.username, ''), users.username),
                display_name = COALESCE(NULLIF(excluded.display_name, ''), users.display_name),
                assigned_model = COALESCE(
                    NULLIF(excluded.assigned_model, ''), users.assigned_model
                ),
                assigned_effort = COALESCE(
                    NULLIF(excluded.assigned_effort, ''), users.assigned_effort
                ),
                limit_5h_pct = excluded.limit_5h_pct,
                limit_weekly_pct = excluded.limit_weekly_pct,
                approved_by = COALESCE(excluded.approved_by, users.approved_by),
                last_knock_at = COALESCE(NULLIF(excluded.last_knock_at, ''), users.last_knock_at),
                sandbox_shell = COALESCE(excluded.sandbox_shell, users.sandbox_shell),
                locale = COALESCE(excluded.locale, users.locale)
            """,
            (
                user_id,
                role,
                username,
                display_name,
                assigned_model,
                assigned_effort,
                limit_5h_pct,
                limit_weekly_pct,
                now,
                approved_by,
                last_knock_at,
                raw_sh,
                locale,
            ),
        )
        self._conn.commit()
        rec = self.get_user(user_id)
        assert rec is not None
        return rec

    def set_role(self, user_id: int, role: str, *, approved_by: int | None = None) -> None:
        if approved_by is not None:
            self._conn.execute(
                "UPDATE users SET role = ?, approved_by = ? WHERE user_id = ?",
                (role, approved_by, user_id),
            )
        else:
            self._conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, user_id))
        self._conn.commit()

    def set_user_model(self, user_id: int, model: str, effort: str) -> None:
        self._conn.execute(
            "UPDATE users SET assigned_model = ?, assigned_effort = ? WHERE user_id = ?",
            (model, effort, user_id),
        )
        self._conn.commit()

    def set_user_limits(
        self, user_id: int, *, limit_5h_pct: float, limit_weekly_pct: float
    ) -> None:
        lim5 = max(0.0, min(100.0, limit_5h_pct))
        limw = max(0.0, min(100.0, limit_weekly_pct))
        self._conn.execute(
            "UPDATE users SET limit_5h_pct = ?, limit_weekly_pct = ? WHERE user_id = ?",
            (lim5, limw, user_id),
        )
        self._conn.commit()

    def set_user_sandbox_shell(self, user_id: int, enabled: bool) -> None:
        self._conn.execute(
            "UPDATE users SET sandbox_shell = ? WHERE user_id = ?",
            (1 if enabled else 0, user_id),
        )
        self._conn.commit()

    def set_user_locale(self, user_id: int, locale: str) -> None:
        self._conn.execute("UPDATE users SET locale = ? WHERE user_id = ?", (locale, user_id))
        self._conn.commit()

    def create_invite(
        self, token_hash: str, *, role: str = "guest", ttl_hours: int = 24
    ) -> InviteRecord:
        expires = (datetime.now(UTC) + timedelta(hours=ttl_hours)).isoformat()
        self._conn.execute(
            "INSERT INTO invite_tokens (token_hash, role, expires_at) VALUES (?, ?, ?)",
            (token_hash, role, expires),
        )
        self._conn.commit()
        return InviteRecord(token_hash=token_hash, role=role, expires_at=expires)

    def consume_invite(
        self, token_hash: str, user_id: int, *, now: datetime | None = None
    ) -> InviteRecord | None:
        now_iso = (now or datetime.now(UTC)).isoformat()
        cur = self._conn.execute(
            "UPDATE invite_tokens SET used_by = ?, used_at = ? "
            "WHERE token_hash = ? AND used_by IS NULL AND expires_at > ?",
            (user_id, now_iso, token_hash, now_iso),
        )
        self._conn.commit()
        if cur.rowcount != 1:
            return None
        row = self._conn.execute(
            "SELECT token_hash, role, expires_at, used_by, used_at "
            "FROM invite_tokens WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        if row is None:
            return None
        return InviteRecord(
            token_hash=str(row[0]),
            role=str(row[1]),
            expires_at=str(row[2]),
            used_by=int(str(row[3])) if row[3] is not None else None,
            used_at=str(row[4]) if row[4] is not None else None,
        )

    def count_active_invites(self, *, now: datetime | None = None) -> int:
        """Return count of unused, unexpired invite tokens."""
        now_iso = (now or datetime.now(UTC)).isoformat()
        row = self._conn.execute(
            "SELECT COUNT(*) FROM invite_tokens WHERE used_by IS NULL AND expires_at > ?",
            (now_iso,),
        ).fetchone()
        return int(str(row[0])) if row is not None else 0

    def revoke_unused_invites(self, *, now: datetime | None = None) -> int:
        """Delete all unused invite tokens and return how many active ones were revoked."""
        active = self.count_active_invites(now=now)
        self._conn.execute("DELETE FROM invite_tokens WHERE used_by IS NULL")
        self._conn.commit()
        return active

    def delete_user(self, user_id: int) -> bool:
        """Delete a non-owner user record (e.g., banned or legacy pending) and its quota rows."""
        cur = self._conn.execute(
            "DELETE FROM users WHERE user_id = ? AND role != 'owner'",
            (user_id,),
        )
        if cur.rowcount == 1:
            self._conn.execute("DELETE FROM user_quota_usage WHERE user_id = ?", (user_id,))
        self._conn.commit()
        return cur.rowcount == 1

    @staticmethod
    def _to_user(row: tuple[object, ...]) -> UserRecord:
        return UserRecord(
            user_id=int(str(row[0])),
            role=str(row[1]),
            username=str(row[2]),
            display_name=str(row[3]),
            assigned_model=str(row[4]),
            assigned_effort=str(row[5]),
            limit_5h_pct=float(str(row[6])),
            limit_weekly_pct=float(str(row[7])),
            created_at=str(row[8]),
            approved_by=int(str(row[9])) if row[9] is not None else None,
            last_knock_at=str(row[10]),
            sandbox_shell=None if len(row) <= 11 or row[11] is None else bool(int(str(row[11]))),
            locale=None if len(row) <= 12 or row[12] is None else str(row[12]),
        )
