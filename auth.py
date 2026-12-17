from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PBKDF2_ITERATIONS = 310_000
VALID_ROLES = ("admin", "user")


@dataclass
class UserAccount:
    """Authenticated user record (never includes password hashes)."""

    id: int
    username: str
    email: str
    role: str
    is_active: bool
    created_at: str
    created_by: Optional[str] = None


class AuthError(ValueError):
    """Raised on authentication or validation failures."""


class AdminPermissionError(PermissionError):
    """Raised when a non-admin attempts an admin-only operation."""


def _hash_password(password: str, salt: Optional[bytes] = None) -> tuple[bytes, bytes]:
    if not password or len(password) < 6:
        raise AuthError("Password must be at least 6 characters long.")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return salt, digest


def _verify_password(password: str, salt: bytes, expected_hash: bytes) -> bool:
    _, candidate = _hash_password_raw(password, salt)
    return hmac.compare_digest(candidate, expected_hash)


def _hash_password_raw(password: str, salt: bytes) -> tuple[bytes, bytes]:
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return salt, digest


class AuthManager:
    """SQLite-backed authentication with strict admin-only account creation."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    role TEXT NOT NULL CHECK(role IN ('admin', 'user')) DEFAULT 'user',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_by TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()

    def ensure_initial_admin(self) -> Optional[tuple[str, str]]:
        """Seed an initial admin only when zero admin accounts exist.

        Reads ADMIN_USERNAME / ADMIN_PASSWORD / ADMIN_EMAIL from environment if set;
        otherwise creates `admin` / `Admin@1234` and returns `(username, password)`
        once so the UI can remind the owner to change it.
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE role = 'admin' LIMIT 1"
            ).fetchone()
            if row is not None:
                return None

            username = (os.getenv("ADMIN_USERNAME") or "admin").strip()
            password = (os.getenv("ADMIN_PASSWORD") or "Admin@1234").strip()
            email = (os.getenv("ADMIN_EMAIL") or "admin@krushibooks.local").strip().lower()
            salt, pw_hash = _hash_password(password)
            conn.execute(
                """
                INSERT INTO users (username, email, role, is_active, salt, password_hash, created_by)
                VALUES (?, ?, 'admin', 1, ?, ?, 'system-bootstrap')
                """,
                (username, email, salt, pw_hash),
            )
            conn.commit()
            return (username, password)

    def has_only_default_admin_password(self) -> bool:
        """Check whether the seeded `admin` account still uses the default `Admin@1234`."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT salt, password_hash FROM users WHERE username = 'admin' AND role = 'admin'"
            ).fetchone()
            if not row:
                return False
            return _verify_password("Admin@1234", row["salt"], row["password_hash"])

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> UserAccount:
        return UserAccount(
            id=int(row["id"]),
            username=str(row["username"]),
            email=str(row["email"]),
            role=str(row["role"]),
            is_active=bool(row["is_active"]),
            created_at=str(row["created_at"]),
            created_by=row["created_by"],
        )

    def authenticate(self, identifier: str, password: str) -> UserAccount:
        """Authenticate an existing active user by username or email."""
        ident = (identifier or "").strip()
        if not ident or not password:
            raise AuthError("Please enter both username/email and password.")

        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM users
                WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE
                LIMIT 1
                """,
                (ident, ident.lower()),
            ).fetchone()

        if row is None or not _verify_password(password, row["salt"], row["password_hash"]):
            raise AuthError("Invalid username/email or password.")

        if not bool(row["is_active"]):
            raise AuthError("This account has been deactivated by an administrator.")

        return self._row_to_user(row)

    def get_user_by_id(self, user_id: int) -> Optional[UserAccount]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._row_to_user(row) if row else None

    def _require_active_admin(self, conn: sqlite3.Connection, acting_admin_id: int) -> UserAccount:
        row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (acting_admin_id,)
        ).fetchone()
        if row is None or row["role"] != "admin" or not bool(row["is_active"]):
            raise AdminPermissionError(
                "Access denied: only a logged-in active administrator can perform this action."
            )
        return self._row_to_user(row)

    def create_user_by_admin(
        self,
        acting_admin_id: int,
        username: str,
        email: str,
        password: str,
        role: str = "user",
    ) -> UserAccount:
        """Create a new user account. Strictly restricted to logged-in admins."""
        clean_user = (username or "").strip()
        clean_email = (email or "").strip().lower()
        clean_role = (role or "user").strip().lower()

        if len(clean_user) < 3:
            raise AuthError("Username must be at least 3 characters.")
        if "@" not in clean_email or "." not in clean_email:
            raise AuthError("Please enter a valid email address.")
        if clean_role not in VALID_ROLES:
            raise AuthError(f"Role must be one of {VALID_ROLES}.")

        salt, pw_hash = _hash_password(password)

        with self._connect() as conn:
            admin_user = self._require_active_admin(conn, acting_admin_id)
            try:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, email, role, is_active, salt, password_hash, created_by)
                    VALUES (?, ?, ?, 1, ?, ?, ?)
                    """,
                    (clean_user, clean_email, clean_role, salt, pw_hash, admin_user.username),
                )
                conn.commit()
                new_id = cur.lastrowid
            except sqlite3.IntegrityError as exc:
                raise AuthError("A user with that username or email already exists.") from exc

            row = conn.execute("SELECT * FROM users WHERE id = ?", (new_id,)).fetchone()
            return self._row_to_user(row)

    def list_users_by_admin(self, acting_admin_id: int) -> list[UserAccount]:
        with self._connect() as conn:
            self._require_active_admin(conn, acting_admin_id)
            rows = conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()
        return [self._row_to_user(r) for r in rows]

    def set_user_active_by_admin(
        self, acting_admin_id: int, target_user_id: int, is_active: bool
    ) -> None:
        with self._connect() as conn:
            self._require_active_admin(conn, acting_admin_id)
            if acting_admin_id == target_user_id and not is_active:
                raise AuthError("You cannot deactivate your own currently logged-in admin account.")
            target = conn.execute(
                "SELECT role FROM users WHERE id = ?", (target_user_id,)
            ).fetchone()
            if target is None:
                raise AuthError("User not found.")
            if target["role"] == "admin" and not is_active:
                active_admins = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1"
                ).fetchone()["cnt"]
                if active_admins <= 1:
                    raise AuthError("Cannot deactivate the last active administrator.")
            conn.execute(
                "UPDATE users SET is_active = ? WHERE id = ?",
                (1 if is_active else 0, target_user_id),
            )
            conn.commit()

    def reset_password_by_admin(
        self, acting_admin_id: int, target_user_id: int, new_password: str
    ) -> None:
        salt, pw_hash = _hash_password(new_password)
        with self._connect() as conn:
            self._require_active_admin(conn, acting_admin_id)
            cur = conn.execute(
                "UPDATE users SET salt = ?, password_hash = ? WHERE id = ?",
                (salt, pw_hash, target_user_id),
            )
            if cur.rowcount == 0:
                raise AuthError("User not found.")
            conn.commit()

    def delete_user_by_admin(self, acting_admin_id: int, target_user_id: int) -> None:
        with self._connect() as conn:
            self._require_active_admin(conn, acting_admin_id)
            if acting_admin_id == target_user_id:
                raise AuthError("You cannot delete your own logged-in admin account.")
            target = conn.execute(
                "SELECT role FROM users WHERE id = ?", (target_user_id,)
            ).fetchone()
            if target is None:
                raise AuthError("User not found.")
            if target["role"] == "admin":
                admin_count = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'"
                ).fetchone()["cnt"]
                if admin_count <= 1:
                    raise AuthError("Cannot delete the last administrator account.")
            conn.execute("DELETE FROM users WHERE id = ?", (target_user_id,))
            conn.commit()

    def change_own_password(
        self, user_id: int, current_password: str, new_password: str
    ) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise AuthError("Account not found.")
            if not _verify_password(current_password, row["salt"], row["password_hash"]):
                raise AuthError("Current password is incorrect.")
            salt, pw_hash = _hash_password(new_password)
            conn.execute(
                "UPDATE users SET salt = ?, password_hash = ? WHERE id = ?",
                (salt, pw_hash, user_id),
            )
            conn.commit()
