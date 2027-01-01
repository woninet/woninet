"""
The account database: a small SQLite file, separate from the monitoring data.

Logging in therefore keeps working when the monitoring database does not, and
copies of the monitoring data carry no password hashes. The schema version is
kept in `PRAGMA user_version`. To change the schema, append to `MIGRATIONS`
and never edit a released entry.
"""

import hashlib
import logging
import os
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

AUTH_DATABASE_NAME = "auth.db"
core_logger = logging.getLogger("core")

MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """,
        """
        CREATE TABLE sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            last_active_at REAL NOT NULL
        )
        """,
        # Browsers that have logged in before, see `LoginThrottle`.
        """
        CREATE TABLE known_browsers (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            created_at REAL NOT NULL
        )
        """,
    ),
)

# Per account, so that the table cannot grow without limit.
MAX_KNOWN_BROWSERS = 20


@dataclass(frozen=True)
class User:
    """An account that can log in."""

    id: int
    username: str


def default_auth_path(config_path: str) -> Path:
    """Return the account database path next to the configuration file."""
    return Path(config_path).resolve().parent / AUTH_DATABASE_NAME


def _token_hash(token: str) -> str:
    # Tokens are long and random, so a fast hash is enough to store them.
    return hashlib.sha256(token.encode()).hexdigest()


class AuthStore:
    """Read and write accounts and sessions."""

    def __init__(self, path: str | Path) -> None:
        """Create or upgrade the database, readable by its owner only."""
        self.path = Path(path)
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        self._restrict_permissions()
        self._migrate()

    def _restrict_permissions(self) -> None:
        if not self.path.stat().st_mode & 0o077:
            return
        try:
            self.path.chmod(0o600)
        except PermissionError:
            # Another user owns the file, e.g. a restored backup in Docker.
            core_logger.warning(
                f"Other users can access {self.path}. Set its permissions to 600."
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:  # commits, or rolls back on an error
                yield connection
        finally:
            connection.close()

    def _migrate(self) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError(
                    f"{self.path} was written by a newer version of woninet."
                )
            for statements in MIGRATIONS[version:]:
                for statement in statements:
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")

    def has_users(self) -> bool:
        """Return whether at least one account exists."""
        with self._connect() as db:
            return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def get_credentials(self, username: str) -> tuple[User, str] | None:
        """Return an account and its password hash."""
        with self._connect() as db:
            row = db.execute(
                "SELECT id, username, password_hash FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        return (User(row[0], row[1]), row[2]) if row else None

    def set_password(self, username: str, password_hash: str) -> None:
        """
        Create an account or replace its password, ending its sessions and
        forgetting its known browsers.
        """
        with self._connect() as db:
            db.execute(
                "INSERT INTO users (username, password_hash, created_at) "
                "VALUES (?, ?, ?) ON CONFLICT (username) "
                "DO UPDATE SET password_hash = excluded.password_hash",
                (username, password_hash, time.time()),
            )
            for table in ("sessions", "known_browsers"):
                db.execute(
                    f"DELETE FROM {table} WHERE user_id = "
                    "(SELECT id FROM users WHERE username = ?)",
                    (username,),
                )

    def update_password_hash(self, user_id: int, old_hash: str, new_hash: str) -> None:
        """
        Store a stronger hash of an unchanged password. Nothing happens if the
        password was changed since `old_hash` was read.
        """
        with self._connect() as db:
            db.execute(
                "UPDATE users SET password_hash = ? WHERE id = ? AND password_hash = ?",
                (new_hash, user_id, old_hash),
            )

    def create_session(self, user_id: int, password_hash: str) -> str | None:
        """
        Start a session and return its token, which is not stored.

        Returns `None` if the password was changed since `password_hash` was
        verified, so a login cannot outlive a password reset.
        """
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._connect() as db:
            created = db.execute(
                "INSERT INTO sessions SELECT ?, id, ?, ? FROM users "
                "WHERE id = ? AND password_hash = ?",
                (_token_hash(token), now, now, user_id, password_hash),
            ).rowcount
        return token if created else None

    def add_known_browser(self, user_id: int) -> str:
        """Remember a browser after a login and return its token."""
        token = secrets.token_urlsafe(32)
        with self._connect() as db:
            db.execute(
                "INSERT INTO known_browsers VALUES (?, ?, ?)",
                (_token_hash(token), user_id, time.time()),
            )
            db.execute(
                "DELETE FROM known_browsers WHERE user_id = ? AND token_hash NOT IN "
                "(SELECT token_hash FROM known_browsers WHERE user_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?)",
                (user_id, user_id, MAX_KNOWN_BROWSERS),
            )
        return token

    def known_browser_key(self, user_id: int, token: str) -> str | None:
        """Return a stable key if the browser has logged in to this account."""
        with self._connect() as db:
            found = db.execute(
                "SELECT 1 FROM known_browsers WHERE token_hash = ? AND user_id = ?",
                (_token_hash(token), user_id),
            ).fetchone()
        return f"browser:{_token_hash(token)}" if found else None

    def forget_browser(self, token: str) -> None:
        """Remove one known browser."""
        with self._connect() as db:
            db.execute(
                "DELETE FROM known_browsers WHERE token_hash = ?", (_token_hash(token),)
            )

    def get_session_user(
        self, token: str, idle_seconds: int, max_seconds: int, active: bool
    ) -> User | None:
        """
        Return the user of a session that has not expired.

        Args:
            token (str): The token from the session cookie.
            idle_seconds (int): Longest time without user activity.
            max_seconds (int): Longest time since login.
            active (bool): Whether this request is user activity, which
                restarts the idle time. Background polling is not.
        """
        now = time.time()
        with self._connect() as db:
            row = db.execute(
                "SELECT users.id, users.username FROM sessions "
                "JOIN users ON users.id = sessions.user_id "
                "WHERE token_hash = ? AND last_active_at > ? "
                "AND sessions.created_at > ?",
                (_token_hash(token), now - idle_seconds, now - max_seconds),
            ).fetchone()
            if row and active:
                db.execute(
                    "UPDATE sessions SET last_active_at = ? WHERE token_hash = ?",
                    (now, _token_hash(token)),
                )
        return User(*row) if row else None

    def delete_session(self, token: str) -> None:
        """End one session."""
        with self._connect() as db:
            db.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
            )

    def delete_expired_sessions(self, idle_seconds: int, max_seconds: int) -> None:
        """Remove sessions that can no longer be used."""
        now = time.time()
        with self._connect() as db:
            db.execute(
                "DELETE FROM sessions WHERE last_active_at <= ? OR created_at <= ?",
                (now - idle_seconds, now - max_seconds),
            )
