"""SQLite 持久化：按用户标识隔离存储反馈行为。"""

import os
import sqlite3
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
    """建表（幂等），并对旧库做列迁移。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                client_id TEXT NOT NULL DEFAULT 'anonymous'
            )
            """
        )
        # 迁移：旧版本表缺少 client_id 列时补上
        columns = {row[1] for row in conn.execute("PRAGMA table_info(feedback)")}
        if "client_id" not in columns:
            conn.execute(
                "ALTER TABLE feedback ADD COLUMN client_id TEXT NOT NULL DEFAULT 'anonymous'"
            )


def save_feedback(feedback: Feedback) -> None:
    """写入一条反馈。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO feedback (listing_id, action, reason, client_id) VALUES (?, ?, ?, ?)",
            (feedback.listing_id, feedback.action, feedback.reason, feedback.client_id),
        )


def load_feedback(client_id: str = DEFAULT_CLIENT_ID) -> list[Feedback]:
    """读取指定用户的反馈（隔离）；不传参时读取匿名用户。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT listing_id, action, reason, client_id FROM feedback WHERE client_id = ?",
            (client_id,),
        ).fetchall()
    return [
        Feedback(listing_id=r[0], action=r[1], reason=r[2], client_id=r[3])
        for r in rows
    ]
