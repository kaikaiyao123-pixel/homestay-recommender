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
        # 房源库存：每个房源的剩余可订房间数
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                listing_id INTEGER PRIMARY KEY,
                available_rooms INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # 预订流水：记录每次成功预订，便于审计
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL,
                client_id TEXT NOT NULL,
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # 客服会话：按 client_id 隔离，不同用户互不可见
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id)"
        )


# ---------------------------------------------------------------- 房源库存与预订

INITIAL_ROOMS = 3  # 每套房源初始可订房间数


def ensure_inventory() -> None:
    """初始化房源库存（幂等，只补缺失房源，不覆盖已扣减的余量）。"""
    from app.seed import load_listings  # 延迟导入，避免 seed 与 database 的加载顺序耦合

    init_db()
    rows = [(item.id, INITIAL_ROOMS) for item in load_listings()]
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO inventory (listing_id, available_rooms) VALUES (?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def get_available_rooms(listing_id: int) -> int:
    """查询单个房源剩余房间数；无记录视为 0。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT available_rooms FROM inventory WHERE listing_id = ?", (listing_id,)
        ).fetchone()
    return int(row[0]) if row else 0


def get_all_available_rooms() -> dict[int, int]:
    """批量读取全部房源余量，供列表/推荐接口一次注入，避免 N+1 查询。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT listing_id, available_rooms FROM inventory").fetchall()
    return {int(r[0]): int(r[1]) for r in rows}


def set_available_rooms(listing_id: int, value: int) -> None:
    """测试/运营用：直接设置余量（不允许负数）。"""
    ensure_inventory()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "UPDATE inventory SET available_rooms = ? WHERE listing_id = ?",
            (max(0, value), listing_id),
        )


def try_book_room(listing_id: int, client_id: str) -> tuple[bool, int, str]:
    """原子预订一间房，返回 (是否成功, 剩余房间, 提示)。

    并发安全的核心：用 BEGIN IMMEDIATE 取得写锁后执行条件 UPDATE
    `WHERE available_rooms > 0`，只有真正扣减到 1 行的请求才算成功。
    先查后减的写法在两人同时读到"剩 1 间"时会双扣，是错误实现。
    """
    ensure_inventory()
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE inventory SET available_rooms = available_rooms - 1 "
            "WHERE listing_id = ? AND available_rooms > 0",
            (listing_id,),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK")
            row = conn.execute(
                "SELECT available_rooms FROM inventory WHERE listing_id = ?", (listing_id,)
            ).fetchone()
            if row is None:
                return False, 0, "房源不存在"
            return False, int(row[0]), "房间已订完"
        conn.execute(
            "INSERT INTO bookings (listing_id, client_id, created_at) VALUES (?, ?, ?)",
            (listing_id, client_id, time.time_ns()),
        )
        remaining = int(
            conn.execute(
                "SELECT available_rooms FROM inventory WHERE listing_id = ?", (listing_id,)
            ).fetchone()[0]
        )
        conn.execute("COMMIT")
        return True, remaining, "预订成功"
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def count_bookings(listing_id: int | None = None) -> int:
    """预订流水条数，便于验证"扣减次数 == 成功预订数"。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        if listing_id is None:
            return int(conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0])
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE listing_id = ?", (listing_id,)
            ).fetchone()[0]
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


# ---------------------------------------------------------------- 客服会话

def create_chat_session(client_id: str, session_id: str) -> None:
    """创建新会话；session_id 由调用方生成（uuid4）。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO chat_sessions (id, client_id, created_at) VALUES (?, ?, ?)",
            (session_id, client_id, time.time_ns()),
        )


def session_belongs_to(session_id: str, client_id: str) -> bool:
    """校验会话归属，防止用户 A 读取用户 B 的对话。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT client_id FROM chat_sessions WHERE id = ?", (session_id,)
        ).fetchone()
    return row is not None and row[0] == client_id


def append_chat_message(session_id: str, role: str, content: str) -> None:
    """追加一条对话消息（role: user / assistant）。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (session_id, role, content, time.time_ns()),
        )


def load_chat_history(session_id: str, limit: int = 20) -> list[dict]:
    """读取会话最近 limit 条消息（按时间正序）。"""
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT role, content FROM (
                SELECT role, content, id FROM chat_messages
                WHERE session_id = ? ORDER BY id DESC LIMIT ?
            ) ORDER BY id ASC
            """,
            (session_id, limit),
        ).fetchall()
    return [{"role": r[0], "content": r[1]} for r in rows]
