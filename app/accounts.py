"""账号存储：SQLite，只保存用户名、密码哈希和封禁状态。

聊天记录不落盘，所以这个库非常小。密码用 PBKDF2-HMAC-SHA256 加盐保存。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import threading
import time
from pathlib import Path

PBKDF2_ROUNDS = 120_000


class AccountStore:
    def __init__(self, path: Path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                username   TEXT PRIMARY KEY,
                salt       BLOB NOT NULL,
                pwd_hash   BLOB NOT NULL,
                banned     INTEGER NOT NULL DEFAULT 0,
                ban_reason TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )
            """
        )
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _hash(password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)

    def _row(self, username: str):
        cur = self._db.execute(
            "SELECT salt, pwd_hash, banned, ban_reason FROM users WHERE username = ?", (username,)
        )
        return cur.fetchone()

    def exists(self, username: str) -> bool:
        with self._lock:
            return self._row(username) is not None

    def register(self, username: str, password: str) -> bool:
        """新用户注册；用户名已存在时返回 False。"""
        with self._lock:
            if self._row(username) is not None:
                return False
            salt = os.urandom(16)
            self._db.execute(
                "INSERT INTO users (username, salt, pwd_hash, created_at) VALUES (?, ?, ?, ?)",
                (username, salt, self._hash(password, salt), time.time()),
            )
            self._db.commit()
            return True

    def verify(self, username: str, password: str) -> bool:
        with self._lock:
            row = self._row(username)
        if row is None:
            return False
        salt, pwd_hash = row[0], row[1]
        return hmac.compare_digest(self._hash(password, salt), pwd_hash)

    def ensure_admin(self, username: str, password: str) -> None:
        """开房者：账号不存在就创建，存在就更新密码，并保证未被封禁。"""
        with self._lock:
            salt = os.urandom(16)
            self._db.execute(
                """
                INSERT INTO users (username, salt, pwd_hash, banned, ban_reason, created_at)
                VALUES (?, ?, ?, 0, '', ?)
                ON CONFLICT(username) DO UPDATE SET
                    salt = excluded.salt, pwd_hash = excluded.pwd_hash,
                    banned = 0, ban_reason = ''
                """,
                (username, salt, self._hash(password, salt), time.time()),
            )
            self._db.commit()

    def is_banned(self, username: str) -> tuple[bool, str]:
        with self._lock:
            row = self._row(username)
        if row is None:
            return False, ""
        return bool(row[2]), row[3]

    def ban(self, username: str, reason: str = "") -> None:
        with self._lock:
            if self._row(username) is None:
                return
            self._db.execute(
                "UPDATE users SET banned = 1, ban_reason = ? WHERE username = ?", (reason, username)
            )
            self._db.commit()

    def unban(self, username: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE users SET banned = 0, ban_reason = '' WHERE username = ?", (username,)
            )
            self._db.commit()

    def banned_users(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT username, ban_reason FROM users WHERE banned = 1 ORDER BY username"
            ).fetchall()
        return [{"name": r[0], "reason": r[1]} for r in rows]
