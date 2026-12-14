"""SQLite 持久化：按用户标识隔离存储反馈，保证同一用户+房源只有最新一条。"""

import os
import sqlite3
import time
from pathlib import Path

from app.models import Feedback

DB_PATH = Path(
    os.getenv(
        "HOMESTAY_DB_PATH",
        str(Path(__file__).parent.parent / "data" / "homestay.db"),
    )
)

DEFAULT_CLIENT_ID = "anonymous"


def init_db() -> None:
    """建表（幂等），并对旧库做列迁移与重复数据清理。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                client_id TEXT NOT NULL DEFAULT 'anonymous',
                updated_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(feedback)")}
        # 迁移旧版本表：补齐后加的列
        if "client_id" not in columns:
            conn.execute(
                "ALTER TABLE feedback ADD COLUMN client_id TEXT NOT NULL DEFAULT 'anonymous'"
            )
        if "updated_at" not in columns:
            conn.execute(
                "ALTER TABLE feedback ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0"
            )
        # 迁移旧数据：同一用户+房源保留 id 最大的一条（即最新）
        conn.execute(
            """
            DELETE FROM feedback
            WHERE id NOT IN (
                SELECT MAX(id) FROM feedback GROUP BY client_id, listing_id
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_user_listing
            ON feedback(client_id, listing_id)
            """
        )


def save_feedback(feedback: Feedback) -> None:
    """写入反馈；同一用户+房源重复提交时覆盖为最新意图。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO feedback (listing_id, action, reason, client_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(client_id, listing_id) DO UPDATE SET
                action = excluded.action,
                reason = excluded.reason,
                updated_at = excluded.updated_at
            """,
            (
                feedback.listing_id,
                feedback.action,
                feedback.reason,
                feedback.client_id,
                time.time_ns(),
            ),
        )


def load_all_feedback() -> list[Feedback]:
    """读取全部用户的反馈（ItemCF 构建物品相似度矩阵需要跨用户数据）。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT listing_id, action, reason, client_id
            FROM feedback
            ORDER BY updated_at ASC, id ASC
            """
        ).fetchall()
    return [
        Feedback(listing_id=r[0], action=r[1], reason=r[2], client_id=r[3])
        for r in rows
    ]


def load_feedback(client_id: str = DEFAULT_CLIENT_ID) -> list[Feedback]:
    """读取指定用户的反馈（按时间升序，最新在后）。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT listing_id, action, reason, client_id
            FROM feedback
            WHERE client_id = ?
            ORDER BY updated_at ASC, id ASC
            """,
            (client_id,),
        ).fetchall()
    return [
        Feedback(listing_id=r[0], action=r[1], reason=r[2], client_id=r[3])
        for r in rows
    ]


# ---------------------------------------------------------------- 用户与认证

def create_user(username: str, password_hash: str) -> int | None:
    """创建用户，返回 user_id；用户名重复时返回 None。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                (username, password_hash, time.time_ns()),
            )
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return None


def get_user_by_name(username: str) -> tuple[int, str] | None:
    """按用户名取 (user_id, password_hash)；不存在返回 None。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE username = ?", (username,)
        ).fetchone()
    return (int(row[0]), str(row[1])) if row else None


def user_exists(user_id: int) -> bool:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            "SELECT 1 FROM users WHERE id = ?", (user_id,)
        ).fetchone() is not None


def migrate_guest_feedback(guest_client_id: str, user_id: int) -> int:
    """把游客反馈迁移到登录用户，返回迁移条数。

    用于游客 → 注册用户的进度保留：迁移后游客标识下的反馈归到 u_<id>。
    若目标用户下已有同一房源反馈，删除游客侧重复项，保持幂等唯一约束。
    """
    init_db()
    target = f"u_{user_id}"
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            DELETE FROM feedback
            WHERE client_id = ? AND listing_id IN (
                SELECT listing_id FROM feedback WHERE client_id = ?
            )
            """,
            (guest_client_id, target),
        )
        cur = conn.execute(
            "UPDATE feedback SET client_id = ? WHERE client_id = ?",
            (target, guest_client_id),
        )
        return cur.rowcount
