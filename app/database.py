"""SQLite 持久化：存储用户反馈行为。"""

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


def init_db() -> None:
    """建表（幂等）。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT ''
            )
            """
        )


def save_feedback(feedback: Feedback) -> None:
    """写入一条反馈。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO feedback (listing_id, action, reason) VALUES (?, ?, ?)",
            (feedback.listing_id, feedback.action, feedback.reason),
        )


def load_feedback() -> list[Feedback]:
    """读取全部反馈。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT listing_id, action, reason FROM feedback"
        ).fetchall()
    return [Feedback(listing_id=r[0], action=r[1], reason=r[2]) for r in rows]
