"""持久化层：按用户标识隔离存储反馈，保证同一用户+房源只有最新一条。

双后端设计（SQLAlchemy Core）：
- 默认 / 测试：SQLite 文件，路径由 DB_PATH 决定（测试可 monkeypatch 到临时文件）。
- 生产：设置 DATABASE_URL=postgresql+pg8000://... 切换到 PostgreSQL。

两种后端共用同一套 SQL（占位符统一用 :named），方言差异由 SQLAlchemy 处理。
对外函数签名保持不变，main.py 与测试无需感知后端类型。
"""

import os
import time
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text

from app.models import Feedback

# DB_PATH 保留：测试 monkeypatch 它来隔离 SQLite 数据库；SQLite 模式下生效。
DB_PATH = Path(
    os.getenv(
        "HOMESTAY_DB_PATH",
        str(Path(__file__).parent.parent / "data" / "homestay.db"),
    )
)

# 由环境变量决定后端。未设置 => SQLite(DB_PATH)；设置 postgresql://... => PostgreSQL。
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

DEFAULT_CLIENT_ID = "anonymous"

_engine = None  # 惰性创建
_engine_key = None  # 当前引擎绑定的后端标识；DB_PATH 变化（测试 monkeypatch）时自动重建


def _is_postgres() -> bool:
    return DATABASE_URL.startswith("postgresql")


def _get_engine():
    global _engine, _engine_key
    # SQLite 模式下把 DB_PATH 纳入 key：测试 monkeypatch 到新临时文件后自动换新引擎，
    # 避免数据串到上一个测试库。PG 模式下 key 固定为连接串。
    key = ("pg", DATABASE_URL) if _is_postgres() else ("sqlite", str(DB_PATH))
    if _engine is None or _engine_key != key:
        if _is_postgres():
            # PostgreSQL: pg8000 是纯 Python 驱动，免编译，Docker 内可直接 pip 安装
            _engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
        else:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _engine = create_engine(
                f"sqlite:///{DB_PATH}",
                connect_args={"check_same_thread": False, "timeout": 30},
                future=True,
            )
        _engine_key = key
    return _engine


def _reset_engine() -> None:
    """供测试在 monkeypatch DB_PATH 后显式重置引擎缓存。"""
    global _engine, _engine_key
    _engine = None
    _engine_key = None


@contextmanager
def _conn():
    """统一的连接上下文：进入时拿到 SQLAlchemy Connection，退出时自动提交/回滚并归还。

    SQL 一律使用 :named 占位符 + 参数字典，SQLite / PostgreSQL 均支持。
    行结果用 row[0] / row["col"] 访问，两种后端都可用。
    """
    engine = _get_engine()
    with engine.begin() as conn:
        yield conn


def _exec(conn, sql: str, params: dict | None = None):
    return conn.execute(text(sql), params or {})


def _integer_primary_key() -> str:
    """SQLite 使用 AUTOINCREMENT，PostgreSQL 使用 SERIAL。"""
    return "SERIAL PRIMARY KEY" if _is_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"


def _migrate_postgres_timestamps(conn) -> None:
    timestamp_columns = {
        ("users", "created_at"),
        ("feedback", "updated_at"),
        ("bookings", "created_at"),
        ("chat_sessions", "created_at"),
        ("chat_messages", "created_at"),
    }
    conditions = " OR ".join(
        "(table_name = '{table}' AND column_name = '{column}')".format(
            table=table, column=column
        )
        for table, column in sorted(timestamp_columns)
    )
    columns = _exec(conn, """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND data_type <> 'bigint'
          AND ({conditions})
    """.format(conditions=conditions)).fetchall()
    for table, column in columns:
        _exec(conn, "ALTER TABLE {table} ALTER COLUMN {column} TYPE BIGINT".format(
            table=table, column=column
        ))


def init_db() -> None:
    """建表（幂等），并对旧 SQLite 库做列迁移与重复数据清理。"""
    if not _is_postgres():
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    integer_primary_key = _integer_primary_key()
    with _conn() as conn:
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS users (
                id {integer_primary_key},
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS feedback (
                id {integer_primary_key},
                listing_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                client_id TEXT NOT NULL DEFAULT 'anonymous',
                updated_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))

        # 旧库迁移（仅 SQLite 需要：PostgreSQL 表结构由 CREATE TABLE IF NOT EXISTS 保证）
        if not _is_postgres():
            columns = {row[1] for row in _exec(conn, "PRAGMA table_info(feedback)")}
            if "client_id" not in columns:
                _exec(conn, "ALTER TABLE feedback ADD COLUMN client_id TEXT NOT NULL DEFAULT 'anonymous'")
            if "updated_at" not in columns:
                _exec(conn, "ALTER TABLE feedback ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0")
            # 迁移旧数据：同一用户+房源保留 id 最大的一条（即最新）
            _exec(conn, """
                DELETE FROM feedback
                WHERE id NOT IN (
                    SELECT MAX(id) FROM feedback GROUP BY client_id, listing_id
                )
            """)

        _exec(conn, """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_user_listing
            ON feedback(client_id, listing_id)
        """)
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS inventory (
                listing_id INTEGER PRIMARY KEY,
                available_rooms INTEGER NOT NULL DEFAULT 0
            )
        """)
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS bookings (
                id {integer_primary_key},
                listing_id INTEGER NOT NULL,
                client_id TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """)
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS chat_messages (
                id {integer_primary_key},
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id)")
        if _is_postgres():
            _migrate_postgres_timestamps(conn)


# ---------------------------------------------------------------- 房源库存与预订

INITIAL_ROOMS = 3  # 每套房源初始可订房间数


def ensure_inventory() -> None:
    """初始化房源库存（幂等，只补缺失房源，不覆盖已扣减的余量）。"""
    from app.seed import load_listings  # 延迟导入，避免 seed 与 database 的加载顺序耦合

    init_db()
    rows = [{"lid": item.id, "n": INITIAL_ROOMS} for item in load_listings()]
    if not rows:
        return
    with _conn() as conn:
        for row in rows:
            _exec(conn, """
                INSERT INTO inventory (listing_id, available_rooms)
                VALUES (:lid, :n)
                ON CONFLICT(listing_id) DO NOTHING
            """, row)


def get_available_rooms(listing_id: int) -> int:
    """查询单个房源剩余房间数；无记录视为 0。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn,
            "SELECT available_rooms FROM inventory WHERE listing_id = :lid",
            {"lid": listing_id},
        ).fetchone()
    return int(row[0]) if row else 0


def get_all_available_rooms() -> dict[int, int]:
    """批量读取全部房源余量，供列表/推荐接口一次注入，避免 N+1 查询。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn, "SELECT listing_id, available_rooms FROM inventory").fetchall()
    return {int(r[0]): int(r[1]) for r in rows}


def set_available_rooms(listing_id: int, value: int) -> None:
    """测试/运营用：直接设置余量（不允许负数）。"""
    ensure_inventory()
    with _conn() as conn:
        _exec(conn,
            "UPDATE inventory SET available_rooms = :v WHERE listing_id = :lid",
            {"v": max(0, value), "lid": listing_id},
        )


def try_book_room(listing_id: int, client_id: str) -> tuple[bool, int, str]:
    """原子预订一间房，返回 (是否成功, 剩余房间, 提示)。

    并发安全的核心：在单个事务内执行条件 UPDATE
    `WHERE available_rooms > 0`，只有真正扣减到 1 行的请求才算成功。
    - PostgreSQL：行级锁天然保证并发安全，条件 UPDATE 阻塞后续事务。
    - SQLite：BEGIN IMMEDIATE 取得写锁后执行条件 UPDATE。
    先查后减的写法在两人同时读到"剩 1 间"时会双扣，是错误实现。
    """
    ensure_inventory()
    engine = _get_engine()
    with engine.begin() as conn:
        if not _is_postgres():
            # SQLite 需要显式写锁；SQLAlchemy 的 begin() 已开启事务，这里用原生语句加 IMMEDIATE
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        cur = conn.execute(text(
            "UPDATE inventory SET available_rooms = available_rooms - 1 "
            "WHERE listing_id = :lid AND available_rooms > 0"
        ), {"lid": listing_id})
        if cur.rowcount != 1:
            row = conn.execute(text(
                "SELECT available_rooms FROM inventory WHERE listing_id = :lid"
            ), {"lid": listing_id}).fetchone()
            if row is None:
                return False, 0, "房源不存在"
            return False, int(row[0]), "房间已订完"
        conn.execute(text(
            "INSERT INTO bookings (listing_id, client_id, created_at) VALUES (:lid, :cid, :ts)"
        ), {"lid": listing_id, "cid": client_id, "ts": time.time_ns()})
        remaining = int(conn.execute(text(
            "SELECT available_rooms FROM inventory WHERE listing_id = :lid"
        ), {"lid": listing_id}).fetchone()[0])
        return True, remaining, "预订成功"


def count_bookings(listing_id: int | None = None) -> int:
    """预订流水条数，便于验证"扣减次数 == 成功预订数"。"""
    init_db()
    with _conn() as conn:
        if listing_id is None:
            return int(_exec(conn, "SELECT COUNT(*) FROM bookings").fetchone()[0])
        return int(_exec(conn,
            "SELECT COUNT(*) FROM bookings WHERE listing_id = :lid",
            {"lid": listing_id},
        ).fetchone()[0])


def list_orders(client_id: str, limit: int = 20, offset: int = 0) -> list[dict]:
    """查询指定身份的订单流水，按预订时间倒序、支持分页。

    只按 client_id 过滤——身份由上层 current_identity 从可信凭证解析，
    客户端无法自报他人身份查单。
    """
    init_db()
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT id, listing_id, client_id, created_at
            FROM bookings
            WHERE client_id = :cid
            ORDER BY created_at DESC, id DESC
            LIMIT :lim OFFSET :off
        """, {"cid": client_id, "lim": limit, "off": offset}).fetchall()
    return [dict(row._mapping) for row in rows]


def count_orders(client_id: str) -> int:
    """指定身份的订单总数（订单列表分页与统计用）。"""
    init_db()
    with _conn() as conn:
        return int(_exec(conn,
            "SELECT COUNT(*) FROM bookings WHERE client_id = :cid",
            {"cid": client_id},
        ).fetchone()[0])


def all_order_listing_ids(client_id: str) -> list[int]:
    """指定身份所有订单的房源 id（统计累计消费用，价格来自房源种子数据）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn,
            "SELECT listing_id FROM bookings WHERE client_id = :cid",
            {"cid": client_id},
        ).fetchall()
    return [int(row[0]) for row in rows]


def save_feedback(feedback: Feedback) -> None:
    """写入反馈；同一用户+房源重复提交时覆盖为最新意图。"""
    init_db()
    with _conn() as conn:
        _exec(conn, """
            INSERT INTO feedback (listing_id, action, reason, client_id, updated_at)
            VALUES (:lid, :action, :reason, :cid, :ts)
            ON CONFLICT(client_id, listing_id) DO UPDATE SET
                action = excluded.action,
                reason = excluded.reason,
                updated_at = excluded.updated_at
        """, {
            "lid": feedback.listing_id,
            "action": feedback.action,
            "reason": feedback.reason,
            "cid": feedback.client_id,
            "ts": time.time_ns(),
        })


def load_all_feedback() -> list[Feedback]:
    """读取全部用户的反馈（ItemCF 构建物品相似度矩阵需要跨用户数据）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, action, reason, client_id
            FROM feedback
            ORDER BY updated_at ASC, id ASC
        """).fetchall()
    return [
        Feedback(listing_id=r[0], action=r[1], reason=r[2], client_id=r[3])
        for r in rows
    ]


def load_feedback(client_id: str = DEFAULT_CLIENT_ID) -> list[Feedback]:
    """读取指定用户的反馈（按时间升序，最新在后）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, action, reason, client_id
            FROM feedback
            WHERE client_id = :cid
            ORDER BY updated_at ASC, id ASC
        """, {"cid": client_id}).fetchall()
    return [
        Feedback(listing_id=r[0], action=r[1], reason=r[2], client_id=r[3])
        for r in rows
    ]


# ---------------------------------------------------------------- 用户与认证

def create_user(username: str, password_hash: str) -> int | None:
    """创建用户，返回 user_id；用户名重复时返回 None。"""
    init_db()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            result = conn.execute(text(
                "INSERT INTO users (username, password_hash, created_at) "
                "VALUES (:u, :p, :ts) RETURNING id"
            ), {"u": username, "p": password_hash, "ts": time.time_ns()})
            return int(result.fetchone()[0])
    except Exception:
        # 用户名唯一约束冲突（两种后端都抛异常，统一处理为 None）
        return None


def get_user_by_name(username: str) -> tuple[int, str] | None:
    """按用户名取 (user_id, password_hash)；不存在返回 None。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn,
            "SELECT id, password_hash FROM users WHERE username = :u",
            {"u": username},
        ).fetchone()
    return (int(row[0]), str(row[1])) if row else None


def user_exists(user_id: int) -> bool:
    init_db()
    with _conn() as conn:
        return _exec(conn,
            "SELECT 1 FROM users WHERE id = :uid",
            {"uid": user_id},
        ).fetchone() is not None


def migrate_guest_feedback(guest_client_id: str, user_id: int) -> int:
    """把游客反馈迁移到登录用户，返回迁移条数。

    用于游客 → 注册用户的进度保留：迁移后游客标识下的反馈归到 u_<id>。
    若目标用户下已有同一房源反馈，删除游客侧重复项，保持幂等唯一约束。
    """
    init_db()
    target = f"u_{user_id}"
    with _conn() as conn:
        _exec(conn, """
            DELETE FROM feedback
            WHERE client_id = :guest AND listing_id IN (
                SELECT listing_id FROM feedback WHERE client_id = :target
            )
        """, {"guest": guest_client_id, "target": target})
        cur = _exec(conn,
            "UPDATE feedback SET client_id = :target WHERE client_id = :guest",
            {"target": target, "guest": guest_client_id},
        )
        return cur.rowcount


# ---------------------------------------------------------------- 客服会话

def create_chat_session(client_id: str, session_id: str) -> None:
    """创建新会话；session_id 由调用方生成（uuid4）。"""
    init_db()
    with _conn() as conn:
        _exec(conn, """
            INSERT INTO chat_sessions (id, client_id, created_at)
            VALUES (:sid, :cid, :ts)
            ON CONFLICT(id) DO UPDATE SET
                client_id = excluded.client_id,
                created_at = excluded.created_at
        """, {"sid": session_id, "cid": client_id, "ts": time.time_ns()})


def session_belongs_to(session_id: str, client_id: str) -> bool:
    """校验会话归属，防止用户 A 读取用户 B 的对话。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn,
            "SELECT client_id FROM chat_sessions WHERE id = :sid",
            {"sid": session_id},
        ).fetchone()
    return row is not None and row[0] == client_id


def append_chat_message(session_id: str, role: str, content: str) -> None:
    """追加一条对话消息（role: user / assistant）。"""
    init_db()
    with _conn() as conn:
        _exec(conn, """
            INSERT INTO chat_messages (session_id, role, content, created_at)
            VALUES (:sid, :role, :content, :ts)
        """, {"sid": session_id, "role": role, "content": content, "ts": time.time_ns()})


def load_chat_history(session_id: str, limit: int = 20) -> list[dict]:
    """读取会话最近 limit 条消息（按时间正序）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT role, content FROM (
                SELECT role, content, id FROM chat_messages
                WHERE session_id = :sid ORDER BY id DESC LIMIT :lim
            ) ORDER BY id ASC
        """, {"sid": session_id, "lim": limit}).fetchall()
    return [{"role": r[0], "content": r[1]} for r in rows]
