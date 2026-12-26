"""持久化层：按用户标识隔离存储反馈，保证同一用户+房源只有最新一条。

双后端设计（SQLAlchemy Core）：
- 默认 / 测试：SQLite 文件，路径由 DB_PATH 决定（测试可 monkeypatch 到临时文件）。
- 生产：设置 DATABASE_URL=postgresql+pg8000://... 切换到 PostgreSQL。

两种后端共用同一套 SQL（占位符统一用 :named），方言差异由 SQLAlchemy 处理。
对外函数签名保持不变，main.py 与测试无需感知后端类型。
"""

import os
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app.models import Feedback

# 业务日期统一按北京时间判定（入住/退房/取消/逾期都以自然日为准）
LOCAL_TZ = ZoneInfo("Asia/Shanghai")
MAX_NIGHTS = 30
# 取消政策：默认入住日前可取消，入住当天及之后不可取消（可用环境变量放开）
CANCEL_SAME_DAY = os.getenv("ALLOW_SAME_DAY_CANCEL", "0") == "1"
ORDER_STATUSES = (
    "pending_payment", "confirmed", "checked_in", "checked_out", "cancelled", "no_show",
)
PAYMENT_STATUSES = ("pending", "paid", "failed", "closed", "refund_pending", "refunded")
# 后台角色：viewer 只读、operator 可处理订单/内容、admin 全部
ROLES = ("user", "viewer", "operator", "admin")
ROLE_LEVEL = {"user": 0, "viewer": 1, "operator": 2, "admin": 3}
# 允许在后台运行时修改的配置（其余配置仍由 .env 决定）
SETTING_KEYS = ("allow_same_day_cancel", "payment_timeout_minutes", "initial_rooms")
# 支付配置：默认自建 Mock 收银台；库存保留时长（分钟）；币种；金额按「分」存储
PAYMENT_PROVIDER = os.getenv("PAYMENT_PROVIDER", "mock").strip().lower() or "mock"
PAYMENT_TIMEOUT_MINUTES = int(os.getenv("PAYMENT_TIMEOUT_MINUTES", "15") or 15)
PAYMENT_CURRENCY = os.getenv("PAYMENT_CURRENCY", "CNY") or "CNY"

# 即时通讯：握手票据有效期、心跳间隔、发送限流与消息长度
IM_TICKET_TTL_SECONDS = int(os.getenv("IM_TICKET_TTL_SECONDS", "60") or 60)
IM_HEARTBEAT_SECONDS = int(os.getenv("IM_WS_HEARTBEAT_SECONDS", "30") or 30)
IM_RATE_LIMIT = int(os.getenv("IM_RATE_LIMIT", "10") or 10)
IM_MAX_CONTENT = 2000
IM_CONVERSATION_STATUSES = ("open", "pending", "closed")
IM_SENDER_TYPES = ("user", "agent", "system")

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

# init_db 幂等 DDL 的进程内缓存。生产 PG 下每次 init_db 要跑 45 条 SQL
# （information_schema introspection 约 21ms），占压测热路径 46ms 的大头。
# 建表/补列/索引/结构迁移都是幂等的，同一数据库进程内只需执行一次；
# 但 _backfill_legacy_bookings（旧单回填）与 _load_runtime_settings（后台配置）
# 必须在每次 init_db 调用时执行——测试依赖回填可重复触发。
_schema_ready: set[tuple] = set()
_schema_lock = threading.Lock()


def _db_identity() -> tuple:
    """当前连接的数据库标识；与 _get_engine 的 key 保持一致。"""
    return ("pg", DATABASE_URL) if _is_postgres() else ("sqlite", str(DB_PATH))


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
    with _schema_lock:
        _schema_ready.clear()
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


def _table_columns(conn, table: str) -> set[str]:
    """读取表已有列名，兼容 SQLite 与 PostgreSQL。"""
    if _is_postgres():
        rows = _exec(conn, """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = :t
        """, {"t": table}).fetchall()
        return {str(row[0]) for row in rows}
    return {str(row[1]) for row in _exec(conn, "PRAGMA table_info({0})".format(table)).fetchall()}


def _ensure_columns(conn, table: str, columns: dict[str, str]) -> None:
    """幂等补列：旧库缺少的列用 ALTER TABLE ADD COLUMN 补齐。"""
    existing = _table_columns(conn, table)
    for name, ddl in columns.items():
        if name not in existing:
            _exec(conn, "ALTER TABLE {t} ADD COLUMN {n} {ddl}".format(t=table, n=name, ddl=ddl))


def _backfill_legacy_bookings(conn) -> None:
    """旧订单（无日期字段）回填为已完成的历史单，不占用未来库存。

    旧实现只有 listing_id/client_id/created_at；回填 check_in=创建日、
    check_out=次日、1 晚 1 间、status=checked_out，并补上订单号与金额快照。
    """
    rows = _exec(conn, """
        SELECT id, listing_id, created_at FROM bookings
        WHERE check_in IS NULL OR check_in = ''
    """).fetchall()
    if not rows:
        return
    from app.seed import get_listing_by_id  # 延迟导入，避免模块加载顺序耦合

    for row in rows:
        booking_id, listing_id = int(row[0]), int(row[1])
        created = int(row[2] or 0)
        try:
            if created > 10 ** 14:  # 纳秒时间戳
                dt = datetime.fromtimestamp(created / 1e9, tz=LOCAL_TZ)
            else:  # 兼容早期秒级时间戳
                dt = datetime.fromtimestamp(created, tz=LOCAL_TZ)
        except Exception:
            dt = datetime.now(LOCAL_TZ)
        day = dt.date()
        listing = get_listing_by_id(listing_id)
        price = int(listing.price_per_night) if listing else 0
        _exec(conn, """
            UPDATE bookings SET
                check_in = :ci, check_out = :co, nights = 1, rooms = 1, guests = 1,
                unit_price = :p, total_price = :p, status = 'checked_out',
                paid_at = :ts, code = :code, updated_at = :ts
            WHERE id = :id
        """, {
            "ci": day.isoformat(),
            "co": (day + timedelta(days=1)).isoformat(),
            "p": price,
            "code": "LEGACY-{0:05d}".format(booking_id),
            "ts": created or time.time_ns(),
            "id": booking_id,
        })



def _migrate_admin_roles(conn) -> None:
    """老库 is_admin=1 的用户自动升级为 admin 角色（幂等）。"""
    _exec(conn, """
        UPDATE users SET role = 'admin'
        WHERE is_admin = 1 AND (role IS NULL OR role = '' OR role = 'user')
    """)


def _load_runtime_settings(conn) -> None:
    """把后台可写配置载入模块级常量，覆盖 .env 默认值。"""
    global CANCEL_SAME_DAY, PAYMENT_TIMEOUT_MINUTES, INITIAL_ROOMS
    rows = _exec(conn, "SELECT key, value FROM admin_settings").fetchall()
    for row in rows:
        key, value = str(row[0]), str(row[1])
        try:
            if key == "allow_same_day_cancel":
                CANCEL_SAME_DAY = value == "1"
            elif key == "payment_timeout_minutes":
                PAYMENT_TIMEOUT_MINUTES = max(1, min(1440, int(value)))
            elif key == "initial_rooms":
                INITIAL_ROOMS = max(1, min(50, int(value)))
        except (ValueError, TypeError):
            continue


def _ensure_schema() -> None:
    """幂等 DDL + 结构迁移：建表/补列/索引/旧库迁移。

    同一数据库在进程内只需执行一次，由 init_db 按 _db_identity() 缓存调用。
    """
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
        # 管理员标记：老库通过幂等 introspection 补列
        _ensure_columns(conn, "users", {
            "is_admin": "INTEGER NOT NULL DEFAULT 0",
            "role": "TEXT NOT NULL DEFAULT 'user'",
            "is_active": "INTEGER NOT NULL DEFAULT 1",
        })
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
                created_at BIGINT NOT NULL DEFAULT 0,
                check_in TEXT,
                check_out TEXT,
                nights INTEGER NOT NULL DEFAULT 1,
                rooms INTEGER NOT NULL DEFAULT 1,
                guests INTEGER NOT NULL DEFAULT 1,
                unit_price INTEGER NOT NULL DEFAULT 0,
                total_price INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'confirmed',
                code TEXT,
                idempotency_key TEXT,
                checked_in_at BIGINT,
                checked_out_at BIGINT,
                cancelled_at BIGINT,
                cancel_reason TEXT NOT NULL DEFAULT '',
                paid_at BIGINT,
                payment_no TEXT,
                hold_expires_at BIGINT,
                updated_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        # 旧库补列（SQLite / PostgreSQL 都走幂等 introspection）
        _ensure_columns(conn, "bookings", {
            "check_in": "TEXT",
            "check_out": "TEXT",
            "nights": "INTEGER NOT NULL DEFAULT 1",
            "rooms": "INTEGER NOT NULL DEFAULT 1",
            "guests": "INTEGER NOT NULL DEFAULT 1",
            "unit_price": "INTEGER NOT NULL DEFAULT 0",
            "total_price": "INTEGER NOT NULL DEFAULT 0",
            "status": "TEXT NOT NULL DEFAULT 'confirmed'",
            "code": "TEXT",
            "idempotency_key": "TEXT",
            "checked_in_at": "BIGINT",
            "checked_out_at": "BIGINT",
            "cancelled_at": "BIGINT",
            "cancel_reason": "TEXT NOT NULL DEFAULT ''",
            "paid_at": "BIGINT",
            "payment_no": "TEXT",
            "hold_expires_at": "BIGINT",
            "updated_at": "BIGINT NOT NULL DEFAULT 0",
        })
        # 按夜库存：每个房源每一天一行，total_rooms 为总房间数，booked_rooms 为已占用
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS room_inventory (
                listing_id INTEGER NOT NULL,
                stay_date TEXT NOT NULL,
                total_rooms INTEGER NOT NULL DEFAULT 0,
                booked_rooms INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (listing_id, stay_date)
            )
        """)
        # 订单占用的夜晚明细（取消/提前退房时按行精确回补库存）
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS booking_nights (
                booking_id INTEGER NOT NULL,
                listing_id INTEGER NOT NULL,
                stay_date TEXT NOT NULL,
                rooms INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (booking_id, stay_date)
            )
        """)
        # 状态流转审计 / 订单时间线
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS booking_events (
                id {integer_primary_key},
                booking_id INTEGER NOT NULL,
                from_status TEXT NOT NULL DEFAULT '',
                to_status TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_room_inventory_date ON room_inventory(stay_date)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_booking_nights_listing ON booking_nights(listing_id, stay_date)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_booking_events_booking ON booking_events(booking_id, id)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_bookings_status ON bookings(status, check_out)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_bookings_hold ON bookings(status, hold_expires_at)")
        # 支付单：一单一支付（重试复用同一支付单，失败后仍可再次支付）
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS payments (
                id {integer_primary_key},
                payment_no TEXT,
                booking_id INTEGER NOT NULL,
                client_id TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                currency TEXT NOT NULL DEFAULT 'CNY',
                provider TEXT NOT NULL DEFAULT 'mock',
                provider_trade_no TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                method TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT,
                paid_at BIGINT,
                closed_at BIGINT,
                refunded_at BIGINT,
                created_at BIGINT NOT NULL DEFAULT 0,
                updated_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        # 支付审计事件：创建/支付成功/失败/关闭/超时/退款/回调拒绝
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS payment_events (
                id {integer_primary_key},
                payment_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_no ON payments(payment_no)")
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_booking ON payments(booking_id)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_payment_events_payment ON payment_events(payment_id, id)")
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
        # 房源图片：种子房源只读，上传的图片单独存表，避免改动房源数据结构
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS listing_images (
                id {integer_primary_key},
                listing_id INTEGER NOT NULL,
                filename TEXT NOT NULL UNIQUE,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                original_name TEXT NOT NULL DEFAULT '',
                is_cover INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                uploaded_by INTEGER NOT NULL DEFAULT 0,
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_listing_images_listing ON listing_images(listing_id, sort_order, id)")
        # 后台操作审计：所有 /api/admin/* 写操作在事务内落一条
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS admin_audit_log (
                id {integer_primary_key},
                actor_id INTEGER NOT NULL DEFAULT 0,
                actor_name TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                target_type TEXT NOT NULL DEFAULT '',
                target_id TEXT NOT NULL DEFAULT '',
                before_json TEXT NOT NULL DEFAULT '',
                after_json TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit_log(created_at DESC, id DESC)")
        # 后台运行时配置（白名单 key，启动加载覆盖内存常量）
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS admin_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_by INTEGER NOT NULL DEFAULT 0,
                updated_at BIGINT NOT NULL DEFAULT 0
            )
        """)
        # 房源覆盖层：种子房源只读，后台编辑写入此表，读取时与 _RAW 合并
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS listing_overrides (
                listing_id INTEGER PRIMARY KEY,
                title TEXT,
                location TEXT,
                price_per_night INTEGER,
                rating REAL,
                tags_json TEXT,
                description TEXT,
                max_guests INTEGER,
                bedrooms INTEGER,
                lat REAL,
                lng REAL,
                is_online INTEGER NOT NULL DEFAULT 1,
                updated_by INTEGER NOT NULL DEFAULT 0,
                updated_at BIGINT NOT NULL DEFAULT 0
            )
        """)
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id)")
        # 即时通讯：每位用户一个固定会话；与 AI 客服的 chat_sessions 完全隔离
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS im_conversations (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                user_id INTEGER,
                subject TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                assigned_to INTEGER,
                last_message_at BIGINT NOT NULL DEFAULT 0,
                unread_user INTEGER NOT NULL DEFAULT 0,
                unread_agent INTEGER NOT NULL DEFAULT 0,
                created_at BIGINT NOT NULL DEFAULT 0,
                closed_at BIGINT
            )
        """)
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_im_conv_client ON im_conversations(client_id)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_im_conv_status ON im_conversations(status, last_message_at DESC)")
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS im_messages (
                id {integer_primary_key},
                conversation_id TEXT NOT NULL,
                sender_type TEXT NOT NULL,
                sender_id TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                client_msg_id TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0,
                read_at BIGINT
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_im_msg_idem ON im_messages(conversation_id, sender_id, client_msg_id)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_im_msg_conv ON im_messages(conversation_id, id)")
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS im_tickets (
                ticket TEXT PRIMARY KEY,
                identity_json TEXT NOT NULL,
                expires_at BIGINT NOT NULL DEFAULT 0,
                consumed INTEGER NOT NULL DEFAULT 0
            )
        """)
        # 移动端：设备推送凭证登记（先只登记不下发；平台为 android/ios）
        _exec(conn, """
            CREATE TABLE IF NOT EXISTS device_tokens (
                id {integer_primary_key},
                user_id INTEGER NOT NULL,
                client_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                token TEXT NOT NULL,
                app_version TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0,
                updated_at BIGINT NOT NULL DEFAULT 0
            )
        """.format(integer_primary_key=integer_primary_key))
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_device_token ON device_tokens(platform, token)")
        _exec(conn, "CREATE INDEX IF NOT EXISTS idx_device_user ON device_tokens(user_id)")
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_bookings_code ON bookings(code)")
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_bookings_idem ON bookings(client_id, idempotency_key)")
        if _is_postgres():
            _migrate_postgres_timestamps(conn)
        _migrate_admin_roles(conn)


def init_db() -> None:
    """确保库结构就绪（幂等），并执行每次调用都必须完成的回填与配置加载。

    - 幂等 DDL + 结构迁移按数据库标识在进程内缓存，同一库只跑一次（原来每次
      调用要跑 45 条 SQL，生产 PG 下 hot path 约 46ms）。
    - 旧订单回填（_backfill_legacy_bookings）必须在每次调用时执行：测试会在
      两次 init_db 之间写入旧结构订单，依赖第二次调用触发回填。
    - 运行时配置（_load_runtime_settings）每次重载：后台可改配置需即时生效。
    """
    key = _db_identity()
    with _schema_lock:
        if key not in _schema_ready:
            _ensure_schema()
            _schema_ready.add(key)
    # 每次调用都执行（合计约 1.5ms，不可缓存）
    with _conn() as conn:
        _backfill_legacy_bookings(conn)
        _load_runtime_settings(conn)


# ---------------------------------------------------------------- 房源库存与预订

INITIAL_ROOMS = 3  # 每套房源总房间数（按夜库存的默认容量）


def today_local() -> date:
    """业务日期：北京时间自然日（入住/退房/取消/逾期统一按此判定）。"""
    return datetime.now(LOCAL_TZ).date()


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _iso(value) -> str:
    return _as_date(value).isoformat()


class _SoldOut(Exception):
    """内部异常：某一晚库存不足，触发事务回滚。"""

    def __init__(self, day: date, remaining: int):
        super().__init__(str(day))
        self.day = day
        self.remaining = remaining


class _BookingFailure(Exception):
    """内部异常：业务校验/状态流转失败，携带 HTTP 语义的错误载荷。"""

    def __init__(self, code: str, message: str, status: int = 409, **extra):
        super().__init__(message)
        self.payload = {"code": code, "message": message, "status": status, **extra}


def ensure_inventory() -> None:
    """初始化房源库存表（幂等）。

    旧版 inventory 表保留作为房源容量基线；按夜库存 room_inventory 在
    首次查询/预订某一天时惰性建行（total_rooms=INITIAL_ROOMS）。
    """
    from app.seed import load_all_listings  # 延迟导入，避免加载顺序耦合

    init_db()
    rows = [{"lid": item.id, "n": INITIAL_ROOMS} for item in load_all_listings()]
    if not rows:
        return
    with _conn() as conn:
        for row in rows:
            _exec(conn, """
                INSERT INTO inventory (listing_id, available_rooms)
                VALUES (:lid, :n)
                ON CONFLICT(listing_id) DO NOTHING
            """, row)


def _ensure_inventory_row(conn, listing_id: int, day: date) -> None:
    """确保某房源某天的库存行存在（默认总容量 INITIAL_ROOMS）。"""
    conn.execute(text("""
        INSERT INTO room_inventory (listing_id, stay_date, total_rooms, booked_rooms)
        VALUES (:lid, :d, :total, 0)
        ON CONFLICT(listing_id, stay_date) DO NOTHING
    """), {"lid": listing_id, "d": _iso(day), "total": INITIAL_ROOMS})


def get_available_rooms(listing_id: int, day: date | None = None) -> int:
    """查询单个房源某天（默认今天）的剩余房间数；未建行视为满容量。"""
    init_db()
    day = day or today_local()
    with _conn() as conn:
        row = _exec(conn, """
            SELECT total_rooms, booked_rooms FROM room_inventory
            WHERE listing_id = :lid AND stay_date = :d
        """, {"lid": listing_id, "d": _iso(day)}).fetchone()
    if not row:
        return INITIAL_ROOMS
    return max(0, int(row[0]) - int(row[1]))


def get_all_available_rooms(day: date | None = None) -> dict[int, int]:
    """批量读取全部房源某天（默认今天）的余量，供列表/推荐一次注入。"""
    from app.seed import all_listing_ids

    init_db()
    day = day or today_local()
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, total_rooms, booked_rooms FROM room_inventory
            WHERE stay_date = :d
        """, {"d": _iso(day)}).fetchall()
    result = {lid: INITIAL_ROOMS for lid in all_listing_ids()}
    for row in rows:
        result[int(row[0])] = max(0, int(row[1]) - int(row[2]))
    return result


def set_available_rooms(listing_id: int, value: int, day: date | None = None) -> None:
    """测试/运营用：把某天（默认今天）的剩余房间数设为 value（不允许负数）。"""
    ensure_inventory()
    day = day or today_local()
    with _conn() as conn:
        _ensure_inventory_row(conn, listing_id, day)
        row = _exec(conn, """
            SELECT booked_rooms FROM room_inventory WHERE listing_id = :lid AND stay_date = :d
        """, {"lid": listing_id, "d": _iso(day)}).fetchone()
        booked = int(row[0]) if row else 0
        _exec(conn, """
            UPDATE room_inventory SET total_rooms = :t
            WHERE listing_id = :lid AND stay_date = :d
        """, {"t": booked + max(0, int(value)), "lid": listing_id, "d": _iso(day)})


def get_calendar(listing_id: int, start: date, end: date) -> list[dict]:
    """查询 [start, end) 每晚的容量与余量；未建行的日期返回满容量。"""
    init_db()
    start, end = _as_date(start), _as_date(end)
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT stay_date, total_rooms, booked_rooms FROM room_inventory
            WHERE listing_id = :lid AND stay_date >= :s AND stay_date < :e
        """, {"lid": listing_id, "s": _iso(start), "e": _iso(end)}).fetchall()
    by_day = {str(r[0]): (int(r[1]), int(r[2])) for r in rows}
    days: list[dict] = []
    cursor = start
    while cursor < end:
        key = _iso(cursor)
        total, booked = by_day.get(key, (INITIAL_ROOMS, 0))
        days.append({
            "date": key,
            "total_rooms": total,
            "remaining": max(0, total - booked),
        })
        cursor += timedelta(days=1)
    return days


def get_min_remaining_batch(listing_ids: list[int], start: date, end: date) -> dict[int, int]:
    """批量版：一次查询多个房源在 [start, end) 的最小每日余量。

    与逐条调用 get_calendar() 再取 min(remaining) 完全等价：
    - 未建行的日期按 (INITIAL_ROOMS, 0) 满房；
    - 每晚余量 = max(0, total - booked)，取区间内最小值；
    - 空 ids 返回空字典。
    用于消除地图找房等列表接口的 N+1 查询。
    """
    if not listing_ids:
        return {}
    init_db()
    start, end = _as_date(start), _as_date(end)
    ids = list(dict.fromkeys(int(i) for i in listing_ids))
    dates = []
    cursor = start
    while cursor < end:
        dates.append(_iso(cursor))
        cursor += timedelta(days=1)
    placeholders = ",".join(":" + "id%d" % i for i in range(len(ids)))
    params = {"id%d" % i: lid for i, lid in enumerate(ids)}
    params["s"] = _iso(start)
    params["e"] = _iso(end)
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, stay_date, total_rooms, booked_rooms
            FROM room_inventory
            WHERE listing_id IN (%s) AND stay_date >= :s AND stay_date < :e
        """ % placeholders, params).fetchall()
    by_listing: dict[int, dict[str, tuple[int, int]]] = {lid: {} for lid in ids}
    for row in rows:
        lid = int(row[0])
        if lid in by_listing:
            by_listing[lid][str(row[1])] = (int(row[2]), int(row[3]))
    out: dict[int, int] = {}
    for lid in ids:
        day_map = by_listing[lid]
        remaining = []
        for d in dates:
            total, booked = day_map.get(d, (INITIAL_ROOMS, 0))
            remaining.append(max(0, total - booked))
        out[lid] = min(remaining) if remaining else 0
    return out


def _booking_to_dict(row, remaining_rooms: int | None = None) -> dict:
    data = dict(row._mapping)
    data["remaining_rooms"] = int(remaining_rooms or 0)
    return data


def _remaining_for_booking(conn, booking_id: int) -> int:
    """订单占用夜晚中的最小剩余房间数（用于响应里展示余量）。"""
    rows = conn.execute(text("""
        SELECT ri.total_rooms, ri.booked_rooms
        FROM booking_nights bn
        JOIN room_inventory ri
          ON ri.listing_id = bn.listing_id AND ri.stay_date = bn.stay_date
        WHERE bn.booking_id = :bid
    """), {"bid": booking_id}).fetchall()
    if not rows:
        return 0
    return min(max(0, int(r[0]) - int(r[1])) for r in rows)


def _insert_booking_event(conn, booking_id: int, from_status: str, to_status: str,
                          actor: str, note: str, ts: int) -> None:
    conn.execute(text("""
        INSERT INTO booking_events (booking_id, from_status, to_status, actor, note, created_at)
        VALUES (:bid, :f, :t, :actor, :note, :ts)
    """), {"bid": booking_id, "f": from_status, "t": to_status, "actor": actor, "note": note, "ts": ts})


def _insert_payment_event(conn, payment_id: int, event_type: str, payload: str, ts: int) -> None:
    conn.execute(text("""
        INSERT INTO payment_events (payment_id, type, payload, created_at)
        VALUES (:pid, :t, :p, :ts)
    """), {"pid": payment_id, "t": event_type, "p": payload, "ts": ts})


def _create_payment_for_booking(conn, booking_id: int, client_id: str,
                                total_yuan: int, now: int) -> dict:
    """为订单创建待支付支付单：金额取订单快照（元→分），返回支付单 dict。

    一单一支付单：支付失败后仍复用同一支付单重试，避免重复支付单与库存歧义。
    """
    amount = int(total_yuan) * 100
    result = conn.execute(text("""
        INSERT INTO payments (
            payment_no, booking_id, client_id, amount, currency, provider,
            status, method, created_at, updated_at
        ) VALUES (NULL, :bid, :cid, :amount, :cur, :prov, 'pending', 'mock_qr', :ts, :ts)
        RETURNING id
    """), {
        "bid": booking_id, "cid": client_id, "amount": amount,
        "cur": PAYMENT_CURRENCY, "prov": PAYMENT_PROVIDER, "ts": now,
    })
    payment_id = int(result.fetchone()[0])
    payment_no = "PAY{0}-{1:04d}".format(datetime.now(LOCAL_TZ).strftime("%Y%m%d"), payment_id)
    conn.execute(text("UPDATE payments SET payment_no = :no WHERE id = :pid"),
                 {"no": payment_no, "pid": payment_id})
    _insert_payment_event(conn, payment_id, "create", "创建支付单 ¥{0:.2f}".format(amount / 100), now)
    row = conn.execute(text("SELECT * FROM payments WHERE id = :pid"),
                       {"pid": payment_id}).fetchone()
    return dict(row._mapping)


def create_booking(
    listing_id: int,
    client_id: str,
    check_in,
    check_out,
    rooms: int = 1,
    guests: int = 1,
    idempotency_key: str = "",
) -> tuple[bool, dict]:
    """多日预订：按夜原子扣减库存，任一晚不足则整单回滚。

    并发安全：单事务内按日期升序执行条件 UPDATE
    `WHERE booked_rooms + :rooms <= total_rooms`，任一晚 rowcount != 1 即回滚；
    PostgreSQL 行级锁、SQLite BEGIN IMMEDIATE 写锁；升序加锁避免交叉日期死锁。
    幂等：同一身份同一 idempotency_key 重复提交返回已创建订单，不重复扣库存。
    """
    from app.seed import get_listing_by_id

    init_db()
    listing = get_listing_by_id(listing_id)
    if listing is None:
        return False, {"code": "LISTING_NOT_FOUND", "message": "房源不存在", "status": 404}

    ci, co = _as_date(check_in), _as_date(check_out)
    nights = (co - ci).days
    if nights < 1:
        return False, {"code": "INVALID_DATES", "message": "离店日期必须晚于入住日期", "status": 422}
    if nights > MAX_NIGHTS:
        return False, {"code": "TOO_MANY_NIGHTS", "message": f"单次最多预订 {MAX_NIGHTS} 晚", "status": 422}
    if ci < today_local():
        return False, {"code": "PAST_CHECK_IN", "message": "入住日期不能早于今天", "status": 422}
    rooms = max(1, int(rooms or 1))
    guests = max(1, int(guests or 1))
    if rooms > 10:
        return False, {"code": "TOO_MANY_ROOMS", "message": "单次最多预订 10 间", "status": 422}
    if guests > int(listing.max_guests) * rooms:
        return False, {"code": "TOO_MANY_GUESTS", "message": "入住人数超过房源可住人数", "status": 422}

    key = (idempotency_key or "").strip() or None
    days = [ci + timedelta(days=i) for i in range(nights)]
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            # 幂等重放：同身份 + 同 key 直接返回原订单
            if key:
                existing = conn.execute(text(
                    "SELECT * FROM bookings WHERE client_id = :cid AND idempotency_key = :k"
                ), {"cid": client_id, "k": key}).fetchone()
                if existing is not None:
                    bid = int(existing._mapping["id"])
                    return True, _booking_to_dict(existing, _remaining_for_booking(conn, bid))

            for day in days:
                _ensure_inventory_row(conn, listing_id, day)
                cur = conn.execute(text("""
                    UPDATE room_inventory
                    SET booked_rooms = booked_rooms + :r
                    WHERE listing_id = :lid AND stay_date = :d
                      AND booked_rooms + :r <= total_rooms
                """), {"r": rooms, "lid": listing_id, "d": _iso(day)})
                if cur.rowcount != 1:
                    row = conn.execute(text("""
                        SELECT total_rooms, booked_rooms FROM room_inventory
                        WHERE listing_id = :lid AND stay_date = :d
                    """), {"lid": listing_id, "d": _iso(day)}).fetchone()
                    remaining = max(0, int(row[0]) - int(row[1])) if row else 0
                    raise _SoldOut(day, remaining)

            now = time.time_ns()
            unit_price = int(listing.price_per_night)
            total_price = unit_price * nights * rooms
            hold_expires_at = now + PAYMENT_TIMEOUT_MINUTES * 60 * 1_000_000_000
            result = conn.execute(text("""
                INSERT INTO bookings (
                    listing_id, client_id, created_at, check_in, check_out,
                    nights, rooms, guests, unit_price, total_price,
                    status, idempotency_key, hold_expires_at, updated_at
                ) VALUES (
                    :lid, :cid, :ts, :ci, :co,
                    :nights, :rooms, :guests, :unit, :total,
                    'pending_payment', :key, :hold, :ts
                ) RETURNING id
            """), {
                "lid": listing_id, "cid": client_id, "ts": now,
                "ci": _iso(ci), "co": _iso(co), "nights": nights,
                "rooms": rooms, "guests": guests,
                "unit": unit_price, "total": total_price, "key": key,
                "hold": hold_expires_at,
            })
            booking_id = int(result.fetchone()[0])
            code = "BK{0}-{1:04d}".format(ci.strftime("%Y%m%d"), booking_id)
            conn.execute(text("UPDATE bookings SET code = :code WHERE id = :id"),
                         {"code": code, "id": booking_id})
            payment = _create_payment_for_booking(conn, booking_id, client_id, total_price, now)
            conn.execute(text("UPDATE bookings SET payment_no = :no WHERE id = :id"),
                         {"no": payment["payment_no"], "id": booking_id})
            for day in days:
                conn.execute(text("""
                    INSERT INTO booking_nights (booking_id, listing_id, stay_date, rooms)
                    VALUES (:bid, :lid, :d, :r)
                """), {"bid": booking_id, "lid": listing_id, "d": _iso(day), "r": rooms})
            _insert_booking_event(conn, booking_id, "", "pending_payment", client_id,
                                  "创建预订，待支付", now)
            row = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                               {"id": booking_id}).fetchone()
            return True, _booking_to_dict(row, _remaining_for_booking(conn, booking_id))
    except _SoldOut as exc:
        return False, {
            "code": "SOLD_OUT",
            "message": "房间已订完",
            "status": 409,
            "date": _iso(exc.day),
            "remaining": exc.remaining,
            "remaining_rooms": exc.remaining,
        }
    except IntegrityError:
        # 并发同 key 撞唯一索引：回读已创建订单，按幂等成功返回
        if key:
            with _conn() as conn:
                existing = _exec(conn,
                    "SELECT * FROM bookings WHERE client_id = :cid AND idempotency_key = :k",
                    {"cid": client_id, "k": key},
                ).fetchone()
                if existing is not None:
                    bid = int(existing._mapping["id"])
                    return True, _booking_to_dict(existing, _remaining_for_booking(conn, bid))
        raise


def try_book_room(listing_id: int, client_id: str) -> tuple[bool, int, str]:
    """兼容旧接口：预订今天入住、明天退房的 1 间房。

    返回 (是否成功, 剩余房间, 提示)，供历史调用与既有测试继续使用。
    """
    today = today_local()
    ok, result = create_booking(
        listing_id, client_id, today, today + timedelta(days=1), rooms=1, guests=1
    )
    if ok:
        return True, int(result.get("remaining_rooms", 0)), "预订成功"
    return False, int(result.get("remaining", 0)), str(result.get("message", "预订失败"))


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


def _release_nights(conn, booking_id: int, stay_date_gte: date | None = None) -> int:
    """释放订单占用的夜晚库存（取消释放全部；提前退房释放今天及之后未住夜）。"""
    sql = "SELECT listing_id, stay_date, rooms FROM booking_nights WHERE booking_id = :bid"
    params: dict = {"bid": booking_id}
    if stay_date_gte is not None:
        sql += " AND stay_date >= :gte"
        params["gte"] = _iso(stay_date_gte)
    rows = conn.execute(text(sql), params).fetchall()
    for row in rows:
        conn.execute(text("""
            UPDATE room_inventory
            SET booked_rooms = CASE WHEN booked_rooms >= :r THEN booked_rooms - :r ELSE 0 END
            WHERE listing_id = :lid AND stay_date = :d
        """), {"r": int(row[2]), "lid": int(row[0]), "d": str(row[1])})
    if rows:
        delete_sql = "DELETE FROM booking_nights WHERE booking_id = :bid"
        if stay_date_gte is not None:
            delete_sql += " AND stay_date >= :gte"
        conn.execute(text(delete_sql), params)
    return len(rows)


def _owned_booking(conn, booking_id: int, client_id: str, acting_as_admin: bool = False):
    """取订单并校验归属；用户侧非本人统一 404，后台代办需显式开启并已在接口层鉴权。"""
    row = conn.execute(text("SELECT * FROM bookings WHERE id = :id"), {"id": booking_id}).fetchone()
    if row is None or (not acting_as_admin and str(row._mapping["client_id"]) != str(client_id)):
        raise _BookingFailure("NOT_FOUND", "订单不存在", 404)
    return row


def _status_error(status: str, action: str) -> str:
    messages = {
        "pending_payment": "订单待支付，请先完成支付",
        "cancelled": "订单已取消",
        "checked_in": "订单已入住",
        "checked_out": "订单已退房",
        "no_show": "订单已逾期未入住",
    }
    return messages.get(status, f"当前状态（{status}）不可{action}")


def _expire_no_shows_in_conn(conn, today: date) -> int:
    """在调用方事务内关闭逾期未入住订单并释放库存。"""
    expired = 0
    rows = conn.execute(text("""
        SELECT * FROM bookings WHERE status = 'confirmed' AND check_out <= :today
    """), {"today": _iso(today)}).fetchall()
    for row in rows:
        bid = int(row._mapping["id"])
        _release_nights(conn, bid)
        now = time.time_ns()
        conn.execute(text("UPDATE bookings SET status = 'no_show', updated_at = :ts WHERE id = :id"),
                     {"ts": now, "id": bid})
        conn.execute(text("""
            INSERT INTO booking_events (booking_id, from_status, to_status, actor, note, created_at)
            VALUES (:bid, 'confirmed', 'no_show', 'system', '逾期未入住，自动关闭', :ts)
        """), {"bid": bid, "ts": now})
        expired += 1
    return expired


def expire_no_shows() -> int:
    """逾期未入住自动关闭：confirmed 且今天 >= 离店日仍未入住 -> no_show 并释放库存。"""
    init_db()
    today = today_local()
    engine = _get_engine()
    with engine.begin() as conn:
        if not _is_postgres():
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        return _expire_no_shows_in_conn(conn, today)


def expire_stale_bookings() -> tuple[int, int]:
    """一次 init_db + 一个事务内完成超时未支付与逾期未入住两轮惰性扫描。"""
    init_db()
    now = time.time_ns()
    today = today_local()
    engine = _get_engine()
    with engine.begin() as conn:
        if not _is_postgres():
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        unpaid = _expire_unpaid_in_conn(conn, now)
        no_show = _expire_no_shows_in_conn(conn, today)
    return unpaid, no_show


def _expire_unpaid_in_conn(conn, now: int) -> int:
    """在调用方事务内关闭超时未支付订单并释放库存。"""
    expired = 0
    rows = conn.execute(text("""
        SELECT id, payment_no FROM bookings
        WHERE status = 'pending_payment'
          AND hold_expires_at IS NOT NULL
          AND hold_expires_at <= :now
    """), {"now": now}).fetchall()
    for row in rows:
        bid = int(row[0])
        payment_no = row[1]
        if payment_no:
            cur = conn.execute(text("""
                UPDATE payments SET status = 'closed', closed_at = :ts, updated_at = :ts
                WHERE payment_no = :no AND status IN ('pending', 'failed')
            """), {"ts": now, "no": payment_no})
            if cur.rowcount != 1:
                # 支付单已支付/已关闭：交给支付或取消流程处理，不在此处动订单
                continue
            pay = conn.execute(text("SELECT id FROM payments WHERE payment_no = :no"),
                               {"no": payment_no}).fetchone()
            if pay is not None:
                _insert_payment_event(conn, int(pay[0]), "timeout", "超时未支付，自动关闭", now)
        cur = conn.execute(text("""
            UPDATE bookings SET status = 'cancelled', cancelled_at = :ts,
                cancel_reason = '超时未支付，自动关闭', updated_at = :ts
            WHERE id = :id AND status = 'pending_payment'
        """), {"ts": now, "id": bid})
        if cur.rowcount != 1:
            continue
        _release_nights(conn, bid)
        _insert_booking_event(conn, bid, "pending_payment", "cancelled", "system",
                              "超时未支付，自动关闭", now)
        expired += 1
    return expired


def expire_unpaid_bookings() -> int:
    """超时未支付自动关闭：pending_payment 且已过 hold_expires_at -> 关支付单、取消订单、释放库存。

    惰性扫描（订单列表/详情/支付查询/支付/下单前触发），条件更新抢占：
    只有支付单仍为 pending/failed 时才关闭，避免与支付成功并发冲突。
    """
    init_db()
    now = time.time_ns()
    engine = _get_engine()
    with engine.begin() as conn:
        if not _is_postgres():
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        return _expire_unpaid_in_conn(conn, now)


def cancel_booking(booking_id: int, client_id: str, reason: str = "",
                   acting_as_admin: bool = False, actor: str = "") -> tuple[bool, dict]:
    """取消订单：仅本人。

    - pending_payment（未支付）：关闭支付单并释放全部占用夜，随时可取消；
    - confirmed（已支付待入住）：入住日前可取消，Mock 即时全额退款并释放库存；
    - 其他状态不可取消。
    """
    init_db()
    expire_unpaid_bookings()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = _owned_booking(conn, booking_id, client_id, acting_as_admin)
            status = str(row._mapping["status"])
            payment_no = row._mapping.get("payment_no")
            now = time.time_ns()

            if status == "pending_payment":
                if payment_no:
                    pay = conn.execute(text("SELECT * FROM payments WHERE payment_no = :no"),
                                       {"no": payment_no}).fetchone()
                    if pay is not None:
                        cur = conn.execute(text("""
                            UPDATE payments SET status = 'closed', closed_at = :ts, updated_at = :ts
                            WHERE id = :pid AND status IN ('pending', 'failed')
                        """), {"ts": now, "pid": int(pay._mapping["id"])})
                        if cur.rowcount != 1:
                            raise _BookingFailure(
                                "INVALID_STATE", "订单状态已变化（可能已支付），请刷新后重试", 409
                            )
                        _insert_payment_event(conn, int(pay._mapping["id"]), "close",
                                              "用户取消未支付订单", now)
                _release_nights(conn, booking_id)
                conn.execute(text("""
                    UPDATE bookings SET status = 'cancelled', cancelled_at = :ts,
                        cancel_reason = :r, updated_at = :ts WHERE id = :id
                """), {"ts": now, "r": reason or "", "id": booking_id})
                _insert_booking_event(conn, booking_id, "pending_payment", "cancelled",
                                      (actor or client_id), reason or "取消未支付订单", now)
                updated = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                       {"id": booking_id}).fetchone()
                data = _booking_to_dict(updated)
                data["refunded"] = False
                return True, data

            if status != "confirmed":
                raise _BookingFailure("INVALID_STATE", _status_error(status, "取消"), 409)
            ci = _as_date(row._mapping["check_in"])
            if not acting_as_admin and not CANCEL_SAME_DAY and today_local() >= ci:
                raise _BookingFailure("CANCEL_DEADLINE", "入住当天及之后不可取消", 409)

            refunded = False
            note = reason or "取消订单"
            if payment_no:
                pay = conn.execute(text("SELECT * FROM payments WHERE payment_no = :no"),
                                   {"no": payment_no}).fetchone()
                if pay is not None and str(pay._mapping["status"]) == "paid":
                    # Mock 网关即时退款：paid -> refunded
                    cur = conn.execute(text("""
                        UPDATE payments SET status = 'refunded', refunded_at = :ts, updated_at = :ts
                        WHERE id = :pid AND status = 'paid'
                    """), {"ts": now, "pid": int(pay._mapping["id"])})
                    if cur.rowcount == 1:
                        refunded = True
                        _insert_payment_event(
                            conn, int(pay._mapping["id"]), "refund",
                            "全额退款 ¥{0:.2f}".format(int(pay._mapping["amount"]) / 100), now,
                        )
                        if not reason:
                            note = "取消订单并全额退款"
            _release_nights(conn, booking_id)
            conn.execute(text("""
                UPDATE bookings SET status = 'cancelled', cancelled_at = :ts,
                    cancel_reason = :r, updated_at = :ts WHERE id = :id
            """), {"ts": now, "r": reason or "", "id": booking_id})
            _insert_booking_event(conn, booking_id, "confirmed", "cancelled", (actor or client_id), note, now)
            updated = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                   {"id": booking_id}).fetchone()
            data = _booking_to_dict(updated)
            data["refunded"] = refunded
            data["refund_amount"] = int(row._mapping["total_price"]) if refunded else 0
            return True, data
    except _BookingFailure as exc:
        return False, exc.payload


def check_in_booking(booking_id: int, client_id: str,
                     acting_as_admin: bool = False, actor: str = "") -> tuple[bool, dict]:
    """办理入住：仅本人、待入住状态、入住日当天至离店日前。"""
    expire_no_shows()
    init_db()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = _owned_booking(conn, booking_id, client_id, acting_as_admin)
            status = str(row._mapping["status"])
            if status != "confirmed":
                raise _BookingFailure("INVALID_STATE", _status_error(status, "办理入住"), 409)
            ci = _as_date(row._mapping["check_in"])
            co = _as_date(row._mapping["check_out"])
            today = today_local()
            if today < ci:
                raise _BookingFailure("NOT_YET", f"未到入住日期（{ci.isoformat()}）", 409)
            if today >= co:
                raise _BookingFailure("CHECK_IN_EXPIRED", "已超过入住期限，订单将自动关闭", 409)
            now = time.time_ns()
            conn.execute(text("""
                UPDATE bookings SET status = 'checked_in', checked_in_at = :ts, updated_at = :ts
                WHERE id = :id
            """), {"ts": now, "id": booking_id})
            conn.execute(text("""
                INSERT INTO booking_events (booking_id, from_status, to_status, actor, note, created_at)
                VALUES (:bid, 'confirmed', 'checked_in', :actor, '办理入住', :ts)
            """), {"bid": booking_id, "actor": actor or client_id, "ts": now})
            updated = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                   {"id": booking_id}).fetchone()
            return True, _booking_to_dict(updated)
    except _BookingFailure as exc:
        return False, exc.payload


def check_out_booking(booking_id: int, client_id: str,
                      acting_as_admin: bool = False, actor: str = "") -> tuple[bool, dict]:
    """办理退房：仅本人、已入住状态；支持提前退房并释放今天及之后的未住夜。"""
    init_db()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = _owned_booking(conn, booking_id, client_id, acting_as_admin)
            status = str(row._mapping["status"])
            if status != "checked_in":
                msg = "尚未办理入住，不能退房" if status == "confirmed" else _status_error(status, "退房")
                raise _BookingFailure("INVALID_STATE", msg, 409)
            today = today_local()
            released = _release_nights(conn, booking_id, stay_date_gte=today)
            now = time.time_ns()
            conn.execute(text("""
                UPDATE bookings SET status = 'checked_out', checked_out_at = :ts, updated_at = :ts
                WHERE id = :id
            """), {"ts": now, "id": booking_id})
            note = "办理退房" if released == 0 else f"办理退房（提前退房，释放 {released} 晚）"
            conn.execute(text("""
                INSERT INTO booking_events (booking_id, from_status, to_status, actor, note, created_at)
                VALUES (:bid, 'checked_in', 'checked_out', :actor, :note, :ts)
            """), {"bid": booking_id, "actor": actor or client_id, "note": note, "ts": now})
            updated = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                   {"id": booking_id}).fetchone()
            return True, _booking_to_dict(updated)
    except _BookingFailure as exc:
        return False, exc.payload


def allowed_actions(status: str, check_in, check_out, today: date | None = None) -> dict:
    """计算订单当前可执行的操作，供前端按钮显隐（后端仍会再次校验）。"""
    today = today or today_local()
    ci, co = _as_date(check_in), _as_date(check_out)
    return {
        "can_pay": status == "pending_payment",
        "can_check_in": status == "confirmed" and ci <= today < co,
        "can_check_out": status == "checked_in",
        "can_cancel": status == "pending_payment" or (
            status == "confirmed" and (CANCEL_SAME_DAY or today < ci)
        ),
    }


_PAYMENT_SELECT = """
    SELECT b.*, p.status AS payment_status, p.amount AS payment_amount,
           p.paid_at AS payment_paid_at, p.provider AS payment_provider,
           p.method AS payment_method, p.provider_trade_no AS provider_trade_no,
           p.refunded_at AS payment_refunded_at
    FROM bookings b
    LEFT JOIN payments p ON p.booking_id = b.id
"""


def list_orders(client_id: str, limit: int = 20, offset: int = 0, status: str = "") -> list[dict]:
    """查询指定身份的订单，按预订时间倒序、支持分页与状态筛选（附带支付状态）。"""
    init_db()
    sql = _PAYMENT_SELECT + " WHERE b.client_id = :cid"
    params: dict = {"cid": client_id, "lim": limit, "off": offset}
    if status:
        sql += " AND b.status = :st"
        params["st"] = status
    sql += " ORDER BY b.created_at DESC, b.id DESC LIMIT :lim OFFSET :off"
    with _conn() as conn:
        rows = _exec(conn, sql, params).fetchall()
    return [dict(row._mapping) for row in rows]


def count_orders(client_id: str, status: str = "") -> int:
    """指定身份的订单总数（订单列表分页用，可按状态筛选）。"""
    init_db()
    sql = "SELECT COUNT(*) FROM bookings WHERE client_id = :cid"
    params: dict = {"cid": client_id}
    if status:
        sql += " AND status = :st"
        params["st"] = status
    with _conn() as conn:
        return int(_exec(conn, sql, params).fetchone()[0])


def get_order_stats(client_id: str) -> tuple[int, int]:
    """有效订单数与累计消费：取消/待支付订单不计入，金额按订单快照 total_price 累加。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, """
            SELECT COUNT(*), COALESCE(SUM(total_price), 0)
            FROM bookings
            WHERE client_id = :cid AND status NOT IN ('cancelled', 'pending_payment')
        """, {"cid": client_id}).fetchone()
    return int(row[0]), int(row[1])


def all_order_listing_ids(client_id: str) -> list[int]:
    """指定身份所有订单的房源 id（兼容旧调用；统计已改用 get_order_stats）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn,
            "SELECT listing_id FROM bookings WHERE client_id = :cid",
            {"cid": client_id},
        ).fetchall()
    return [int(row[0]) for row in rows]


def get_booking_detail(booking_id: int, client_id: str) -> tuple[bool, dict]:
    """订单详情 + 状态事件时间线 + 支付事件；非本人返回 404。"""
    init_db()
    with _conn() as conn:
        row = conn.execute(
            text(_PAYMENT_SELECT + " WHERE b.id = :id"), {"id": booking_id}
        ).fetchone()
        if row is None or str(row._mapping["client_id"]) != str(client_id):
            return False, {"code": "NOT_FOUND", "message": "订单不存在", "status": 404}
        events = conn.execute(text("""
            SELECT from_status, to_status, actor, note, created_at
            FROM booking_events WHERE booking_id = :bid ORDER BY id ASC
        """), {"bid": booking_id}).fetchall()
        data = _booking_to_dict(row)
        data["events"] = [dict(e._mapping) for e in events]
        pay = conn.execute(text("SELECT id FROM payments WHERE booking_id = :bid"),
                           {"bid": booking_id}).fetchone()
        if pay is not None:
            pevents = conn.execute(text("""
                SELECT type, payload, created_at FROM payment_events
                WHERE payment_id = :pid ORDER BY id ASC
            """), {"pid": int(pay[0])}).fetchall()
            data["payment_events"] = [dict(e._mapping) for e in pevents]
        else:
            data["payment_events"] = []
        return True, data


# ---------------------------------------------------------------- 在线支付

def _payment_payload(conn, payment: dict, booking: dict) -> dict:
    """支付单响应载荷：支付单字段 + 订单关键信息 + 支付事件时间线。"""
    data = dict(payment)
    data["booking_status"] = booking.get("status", "")
    data["code"] = booking.get("code", "")
    data["hold_expires_at"] = booking.get("hold_expires_at")
    data["booking_total_price"] = int(booking.get("total_price") or 0)
    data["check_in"] = booking.get("check_in", "")
    data["check_out"] = booking.get("check_out", "")
    data["nights"] = int(booking.get("nights") or 0)
    data["rooms"] = int(booking.get("rooms") or 1)
    data["guests"] = int(booking.get("guests") or 1)
    pevents = conn.execute(text("""
        SELECT type, payload, created_at FROM payment_events
        WHERE payment_id = :pid ORDER BY id ASC
    """), {"pid": int(payment["id"])}).fetchall()
    data["events"] = [dict(e._mapping) for e in pevents]
    return data


def _load_payment(conn, payment_no: str):
    return conn.execute(text("SELECT * FROM payments WHERE payment_no = :no"),
                        {"no": payment_no}).fetchone()


def get_payment(payment_no: str, client_id: str = "") -> tuple[bool, dict]:
    """查询支付单（含订单状态与支付事件）。

    client_id 非空时校验归属，非本人与不存在统一返回 404（不暴露存在性）；
    回调验签通过后传空串可跳过归属校验（由网关签名保证可信）。
    """
    expire_unpaid_bookings()
    init_db()
    with _conn() as conn:
        pay = _load_payment(conn, payment_no)
        if pay is None or (client_id and str(pay._mapping["client_id"]) != str(client_id)):
            return False, {"code": "NOT_FOUND", "message": "支付单不存在", "status": 404}
        booking = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                               {"id": int(pay._mapping["booking_id"])}).fetchone()
        return True, _payment_payload(
            conn, dict(pay._mapping), dict(booking._mapping) if booking else {}
        )


def apply_payment_result(payment_no: str, client_id: str, success: bool,
                         actor: str = "", provider_trade_no: str = "") -> tuple[bool, dict]:
    """应用支付结果（Mock 收银台确认或网关回调共用）。

    并发与幂等：
    - 支付成功用条件 UPDATE `WHERE status IN ('pending','failed')` 抢占，
      重复支付/重复回调读到已 paid 直接返回成功，不重复改状态；
    - 订单同步用条件 UPDATE `WHERE status='pending_payment'`，若订单已被超时/取消
      关闭则整事务回滚，不会出现「已支付但订单已取消」的不一致；
    - 支付失败仅把支付单置 failed 并记事件，订单仍待支付可重试。
    """
    expire_unpaid_bookings()
    init_db()
    now = time.time_ns()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            pay = _load_payment(conn, payment_no)
            if pay is None or (client_id and str(pay._mapping["client_id"]) != str(client_id)):
                raise _BookingFailure("NOT_FOUND", "支付单不存在", 404)
            p = dict(pay._mapping)
            pid, bid = int(p["id"]), int(p["booking_id"])
            booking = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                   {"id": bid}).fetchone()
            if booking is None:
                raise _BookingFailure("NOT_FOUND", "订单不存在", 404)
            b = dict(booking._mapping)
            status = str(p["status"])

            if success:
                if status == "paid":
                    return True, _payment_payload(conn, p, b)
                if status not in ("pending", "failed"):
                    raise _BookingFailure("INVALID_STATE", "支付单已关闭，无法支付", 409)
                if str(b["status"]) != "pending_payment":
                    raise _BookingFailure("INVALID_STATE", "订单当前状态不可支付", 409)
                hold = int(b.get("hold_expires_at") or 0)
                if hold and now >= hold:
                    raise _BookingFailure("PAYMENT_EXPIRED", "支付已超时，请重新下单", 409)
                trade_no = provider_trade_no or p.get("provider_trade_no") or (
                    "MOCK-" + payment_no
                )
                cur = conn.execute(text("""
                    UPDATE payments SET status = 'paid', paid_at = :ts,
                        provider_trade_no = :tn, updated_at = :ts
                    WHERE id = :pid AND status IN ('pending', 'failed')
                """), {"ts": now, "tn": trade_no, "pid": pid})
                if cur.rowcount != 1:
                    fresh = conn.execute(text("SELECT * FROM payments WHERE id = :pid"),
                                         {"pid": pid}).fetchone()
                    if fresh is not None and str(fresh._mapping["status"]) == "paid":
                        return True, _payment_payload(conn, dict(fresh._mapping), b)
                    raise _BookingFailure("INVALID_STATE", "支付单状态已变化，请刷新重试", 409)
                cur2 = conn.execute(text("""
                    UPDATE bookings SET status = 'confirmed', paid_at = :ts, updated_at = :ts
                    WHERE id = :bid AND status = 'pending_payment'
                """), {"ts": now, "bid": bid})
                if cur2.rowcount != 1:
                    raise _BookingFailure("INVALID_STATE", "订单当前状态不可支付", 409)
                _insert_payment_event(
                    conn, pid, "pay", "支付成功 ¥{0:.2f}".format(int(p["amount"]) / 100), now
                )
                _insert_booking_event(conn, bid, "pending_payment", "confirmed",
                                      actor or str(p["client_id"]), "支付成功", now)
                fresh = conn.execute(text("SELECT * FROM payments WHERE id = :pid"),
                                     {"pid": pid}).fetchone()
                fresh_b = conn.execute(text("SELECT * FROM bookings WHERE id = :bid"),
                                       {"bid": bid}).fetchone()
                return True, _payment_payload(
                    conn, dict(fresh._mapping), dict(fresh_b._mapping)
                )

            # 支付失败
            if status in ("pending", "failed"):
                conn.execute(text(
                    "UPDATE payments SET status = 'failed', updated_at = :ts WHERE id = :pid"
                ), {"ts": now, "pid": pid})
                _insert_payment_event(conn, pid, "fail", "支付失败", now)
                fresh = conn.execute(text("SELECT * FROM payments WHERE id = :pid"),
                                     {"pid": pid}).fetchone()
                return True, _payment_payload(conn, dict(fresh._mapping), b)
            if status == "paid":
                # 已支付后收到失败通知：忽略并返回当前状态（幂等确认）
                return True, _payment_payload(conn, p, b)
            raise _BookingFailure("INVALID_STATE", "支付单已关闭", 409)
    except _BookingFailure as exc:
        return False, exc.payload


def record_payment_event(payment_no: str, event_type: str, payload: str = "") -> None:
    """记录支付审计事件（如回调金额不一致被拒绝）。"""
    init_db()
    with _conn() as conn:
        pay = _load_payment(conn, payment_no)
        if pay is not None:
            _insert_payment_event(conn, int(pay._mapping["id"]), event_type,
                                  payload, time.time_ns())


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


def get_user_auth_by_name(username: str) -> tuple[int, str, str, bool] | None:
    """登录一次查询：按用户名取 (user_id, password_hash, role, is_admin)。

    role 缺失按 'user'；is_admin 与 is_admin_user 同口径（role=='admin' 或旧 is_admin 列=1）。
    """
    init_db()
    with _conn() as conn:
        row = _exec(conn,
            "SELECT id, password_hash, role, is_admin FROM users WHERE username = :u",
            {"u": username},
        ).fetchone()
    if not row:
        return None
    role = str(row[2] or "user")
    is_admin = role == "admin" or int(row[3] or 0) == 1
    return int(row[0]), str(row[1]), role, is_admin


def user_exists(user_id: int) -> bool:
    init_db()
    with _conn() as conn:
        return _exec(conn,
            "SELECT 1 FROM users WHERE id = :uid AND is_active = 1",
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


# ---------------------------------------------------------------- 管理员与房源图片

def is_admin_user(user_id: int) -> bool:
    """查询用户是否为管理员（以 role 为准，兼容老 is_admin 列）。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT role, is_admin FROM users WHERE id = :uid", {"uid": user_id}).fetchone()
    return bool(row and (str(row[0]) == "admin" or int(row[1] or 0) == 1))


def ensure_admin_user(username: str, password_hash: str) -> int | None:
    """启动时按环境变量自动创建/提升管理员，返回 user_id。

    用户不存在则创建并置 is_admin=1；已存在则只提升标记，不改密码。
    这样 .env 改密码不会让已有账号被意外重置，也不会产生弱默认口令。
    """
    init_db()
    uid = None
    with _conn() as conn:
        row = _exec(conn, "SELECT id FROM users WHERE username = :u", {"u": username}).fetchone()
        if row is None:
            result = conn.execute(text(
                "INSERT INTO users (username, password_hash, created_at, is_admin, role) "
                "VALUES (:u, :p, :ts, 1, 'admin') RETURNING id"
            ), {"u": username, "p": password_hash, "ts": time.time_ns()})
            uid = int(result.fetchone()[0])
        else:
            uid = int(row[0])
            _exec(conn, "UPDATE users SET is_admin = 1, role = 'admin' WHERE id = :uid", {"uid": uid})
    return uid


def _image_to_dict(row) -> dict:
    m = row._mapping
    filename = str(m["filename"])
    return {
        "id": int(m["id"]),
        "listing_id": int(m["listing_id"]),
        "filename": filename,
        "url": "/uploads/" + filename,
        "width": int(m["width"]),
        "height": int(m["height"]),
        "size_bytes": int(m["size_bytes"]),
        "original_name": str(m["original_name"] or ""),
        "is_cover": bool(m["is_cover"]),
        "sort_order": int(m["sort_order"]),
        "uploaded_by": int(m["uploaded_by"]),
        "created_at": int(m["created_at"]),
    }


_IMAGE_ORDER = "ORDER BY sort_order ASC, id ASC"


def list_listing_images(listing_id: int) -> list[dict]:
    """按 sort_order 返回房源图片（含 /uploads/ URL）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn,
            "SELECT * FROM listing_images WHERE listing_id = :lid " + _IMAGE_ORDER,
            {"lid": listing_id},
        ).fetchall()
    return [_image_to_dict(r) for r in rows]


def _cover_map_from_conn(conn, ids: list[int]) -> dict[int, str]:
    """在给定连接上批量取封面 URL（封面优先、sort_order 升序、id 升序取首张）。"""
    if not ids:
        return {}
    placeholders = ",".join(":id%d" % i for i in range(len(ids)))
    params = {"id%d" % i: lid for i, lid in enumerate(ids)}
    rows = _exec(conn, """
        SELECT listing_id, filename FROM listing_images
        WHERE listing_id IN (%s)
        ORDER BY listing_id ASC, is_cover DESC, sort_order ASC, id ASC
    """ % placeholders, params).fetchall()
    out: dict[int, str] = {}
    for row in rows:
        lid = int(row[0])
        if lid not in out:
            out[lid] = "/uploads/" + str(row[1])
    return out


def cover_for_listings(listing_ids: list[int]) -> dict[int, str]:
    """批量取封面 URL（列表页/订单/地图用，避免 N+1）。

    一次 SQL 取全部房源的图片，再在内存中按「封面优先、排序号升序、id 升序」
    取每个房源的第一张，语义与逐条 `ORDER BY ... LIMIT 1` 完全等价。
    """
    init_db()
    if not listing_ids:
        return {}
    ids = list(dict.fromkeys(int(i) for i in listing_ids))
    with _conn() as conn:
        return _cover_map_from_conn(conn, ids)


def rooms_and_covers_for_listings(
    listing_ids: list[int], day: date | None = None
) -> tuple[dict[int, int], dict[int, str]]:
    """一次连接批量取指定房源当天余量与封面 URL（列表/推荐共用）。

    分别等价于对同一批 id 调用 get_all_available_rooms() 与 cover_for_listings()：
    - 未建库存行的房源余量默认 INITIAL_ROOMS，余量 = max(0, total - booked)；
    - 封面规则同 cover_for_listings；
    - 空 id 返回 ({}, {})。
    合并后只执行一次 init_db 与一次事务，减少每请求的固定开销。
    """
    from app.seed import all_listing_ids

    init_db()
    ids = list(dict.fromkeys(int(i) for i in listing_ids))
    if not ids:
        return {}, {}
    day = day or today_local()
    placeholders = ",".join(":id%d" % i for i in range(len(ids)))
    params = {"id%d" % i: lid for i, lid in enumerate(ids)}
    params["d"] = _iso(day)
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, total_rooms, booked_rooms FROM room_inventory
            WHERE stay_date = :d AND listing_id IN (%s)
        """ % placeholders, params).fetchall()
        covers = _cover_map_from_conn(conn, ids)
    known = set(all_listing_ids())
    rooms = {lid: INITIAL_ROOMS for lid in ids if lid in known}
    for row in rows:
        lid = int(row[0])
        if lid in rooms:
            rooms[lid] = max(0, int(row[1]) - int(row[2]))
    return rooms, covers


def get_listing_image(image_id: int) -> dict | None:
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT * FROM listing_images WHERE id = :iid", {"iid": image_id}).fetchone()
    return _image_to_dict(row) if row else None


def count_listing_images(listing_id: int) -> int:
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT COUNT(*) FROM listing_images WHERE listing_id = :lid",
                    {"lid": listing_id}).fetchone()
    return int(row[0])


def count_listing_images_batch(listing_ids: list[int]) -> dict[int, int]:
    """一次 GROUP BY 批量取多个房源的图片数（后台列表用，避免逐条 COUNT）。"""
    init_db()
    ids = list(dict.fromkeys(int(i) for i in listing_ids))
    if not ids:
        return {}
    placeholders = ",".join(":id%d" % i for i in range(len(ids)))
    params = {"id%d" % i: lid for i, lid in enumerate(ids)}
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, COUNT(*) FROM listing_images
            WHERE listing_id IN (%s) GROUP BY listing_id
        """ % placeholders, params).fetchall()
    return {int(row[0]): int(row[1]) for row in rows}


def add_listing_image(
    listing_id: int, filename: str, width: int, height: int,
    size_bytes: int, original_name: str, uploaded_by: int,
) -> dict:
    """新增图片记录；首张自动成为封面，sort_order 顺延。返回完整记录。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT COALESCE(MAX(sort_order), 0), COUNT(*) FROM listing_images WHERE listing_id = :lid",
                    {"lid": listing_id}).fetchone()
        order, count = int(row[0]) + 1, int(row[1])
        result = conn.execute(text("""
            INSERT INTO listing_images (
                listing_id, filename, width, height, size_bytes,
                original_name, is_cover, sort_order, uploaded_by, created_at
            ) VALUES (:lid, :fn, :w, :h, :sz, :orig, :cover, :ord, :uid, :ts)
            RETURNING id
        """), {
            "lid": listing_id, "fn": filename, "w": width, "h": height,
            "sz": size_bytes, "orig": (original_name or "")[:200],
            "cover": 1 if count == 0 else 0, "ord": order,
            "uid": uploaded_by, "ts": time.time_ns(),
        })
        image_id = int(result.fetchone()[0])
        row = _exec(conn, "SELECT * FROM listing_images WHERE id = :iid", {"iid": image_id}).fetchone()
    return _image_to_dict(row)


def set_cover_image(image_id: int) -> dict | None:
    """设为封面：同一房源其它图片自动取消封面，返回更新后的记录。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT listing_id FROM listing_images WHERE id = :iid", {"iid": image_id}).fetchone()
        if row is None:
            return None
        lid = int(row[0])
        _exec(conn, """
            UPDATE listing_images
            SET is_cover = CASE WHEN id = :iid THEN 1 ELSE 0 END
            WHERE listing_id = :lid
        """, {"iid": image_id, "lid": lid})
        row = _exec(conn, "SELECT * FROM listing_images WHERE id = :iid", {"iid": image_id}).fetchone()
    return _image_to_dict(row)


def reorder_listing_images(listing_id: int, image_ids: list[int]) -> bool:
    """批量排序：仅接受该房源下完整的 id 集合，否则拒绝（避免夹带他人图片）。"""
    init_db()
    with _conn() as conn:
        rows = _exec(conn, "SELECT id FROM listing_images WHERE listing_id = :lid",
                     {"lid": listing_id}).fetchall()
        owned = {int(r[0]) for r in rows}
        submitted = set(image_ids)
        if not owned or len(image_ids) != len(owned) or submitted != owned or len(set(image_ids)) != len(image_ids):
            return False
        for order, iid in enumerate(image_ids, start=1):
            _exec(conn, "UPDATE listing_images SET sort_order = :ord WHERE id = :iid",
                  {"ord": order, "iid": iid})
    return True


def delete_listing_image(image_id: int) -> dict | None:
    """删除记录并返回被删记录（磁盘文件由调用方删除）；删封面后自动顺延下一张。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT * FROM listing_images WHERE id = :iid", {"iid": image_id}).fetchone()
        if row is None:
            return None
        info = _image_to_dict(row)
        lid, was_cover = info["listing_id"], info["is_cover"]
        _exec(conn, "DELETE FROM listing_images WHERE id = :iid", {"iid": image_id})
        if was_cover:
            nxt = _exec(conn, "SELECT id FROM listing_images WHERE listing_id = :lid " + _IMAGE_ORDER + " LIMIT 1",
                        {"lid": lid}).fetchone()
            if nxt:
                _exec(conn, "UPDATE listing_images SET is_cover = 1 WHERE id = :iid", {"iid": int(nxt[0])})
    return info


# ---------------------------------------------------------------- 运营后台：角色、审计与设置

def get_user_role(user_id: int) -> tuple[str, bool]:
    """返回 (role, is_active)；用户不存在视为停用。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT role, is_active FROM users WHERE id = :uid",
                    {"uid": user_id}).fetchone()
    return (str(row[0] or "user"), bool(row[1])) if row else ("user", False)


def write_audit_log(
    actor_id: int, actor_name: str, action: str,
    target_type: str = "", target_id: str = "",
    before: str = "", after: str = "", ip: str = "",
) -> None:
    """记录后台写操作；调用方通常在同一事务外调用，失败不影响主流程。"""
    init_db()
    with _conn() as conn:
        _exec(conn, """
            INSERT INTO admin_audit_log (
                actor_id, actor_name, action, target_type, target_id,
                before_json, after_json, ip, created_at
            ) VALUES (:aid, :aname, :act, :ttype, :tid, :before, :after, :ip, :ts)
        """, {
            "aid": actor_id, "aname": actor_name[:64], "act": action[:64],
            "ttype": target_type[:32], "tid": str(target_id)[:64],
            "before": before[:2000], "after": after[:2000], "ip": ip[:64],
            "ts": time.time_ns(),
        })


def list_audit_log(limit: int = 50, offset: int = 0, action: str = "",
                   actor_id: int | None = None) -> tuple[int, list[dict]]:
    init_db()
    where, params = [], {"lim": limit, "off": offset}
    if action:
        where.append("action = :act"); params["act"] = action
    if actor_id is not None:
        where.append("actor_id = :aid"); params["aid"] = actor_id
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with _conn() as conn:
        total = int(_exec(conn, "SELECT COUNT(*) FROM admin_audit_log" + clause, params).fetchone()[0])
        rows = _exec(conn, "SELECT * FROM admin_audit_log" + clause +
                     " ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off", params).fetchall()
    return total, [dict(r._mapping) for r in rows]


def get_settings() -> dict:
    """返回当前生效的后台配置（默认值 + 覆盖值）。"""
    init_db()
    out = {
        "allow_same_day_cancel": "1" if CANCEL_SAME_DAY else "0",
        "payment_timeout_minutes": str(PAYMENT_TIMEOUT_MINUTES),
        "initial_rooms": str(INITIAL_ROOMS),
    }
    with _conn() as conn:
        rows = _exec(conn, "SELECT key, value, updated_by, updated_at FROM admin_settings").fetchall()
    for r in rows:
        out[str(r[0])] = str(r[1])
    return out


def set_setting(key: str, value: str, actor_id: int) -> bool:
    """写入白名单配置并立即更新内存常量；非法 key 返回 False。"""
    global CANCEL_SAME_DAY, PAYMENT_TIMEOUT_MINUTES, INITIAL_ROOMS
    if key not in SETTING_KEYS:
        return False
    try:
        if key == "allow_same_day_cancel":
            if value not in ("0", "1"):
                return False
            new_value = "1" if value == "1" else "0"
        else:
            bound = (1, 1440) if key == "payment_timeout_minutes" else (1, 50)
            num = int(value)
            if not bound[0] <= num <= bound[1]:
                return False
            new_value = str(num)
    except (ValueError, TypeError):
        return False
    init_db()
    with _conn() as conn:
        _exec(conn, """
            INSERT INTO admin_settings (key, value, updated_by, updated_at)
            VALUES (:k, :v, :uid, :ts)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value, updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
        """, {"k": key, "v": new_value, "uid": actor_id, "ts": time.time_ns()})
        _load_runtime_settings(conn)
    return True


def list_users_admin(limit: int = 50, offset: int = 0, keyword: str = "",
                     role: str = "") -> tuple[int, list[dict]]:
    """后台用户列表：附带订单数、有效消费与反馈数（跨用户聚合）。"""
    init_db()
    where, params = [], {"lim": limit, "off": offset}
    if keyword:
        where.append("u.username LIKE :kw"); params["kw"] = "%" + keyword[:64] + "%"
    if role:
        where.append("u.role = :r"); params["r"] = role
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with _conn() as conn:
        total = int(_exec(conn, "SELECT COUNT(*) FROM users u" + clause, params).fetchone()[0])
        rows = _exec(conn, """
            SELECT u.id, u.username, u.role, u.is_admin, u.is_active, u.created_at,
                   (SELECT COUNT(*) FROM bookings b WHERE b.client_id = 'u_' || CAST(u.id AS TEXT)
                      AND b.status NOT IN ('cancelled','pending_payment')) AS order_count,
                   (SELECT COALESCE(SUM(b.total_price),0) FROM bookings b
                      WHERE b.client_id = 'u_' || CAST(u.id AS TEXT)
                        AND b.status NOT IN ('cancelled','pending_payment')) AS total_spent,
                   (SELECT COUNT(*) FROM feedback f
                      WHERE f.client_id = 'u_' || CAST(u.id AS TEXT)) AS feedback_count
            FROM users u
        """ + clause + " ORDER BY u.id ASC LIMIT :lim OFFSET :off", params).fetchall()
    return total, [dict(r._mapping) for r in rows]


def update_user_admin(user_id: int, role: str | None = None,
                      is_active: bool | None = None) -> dict | None:
    """修改用户角色/启停；返回 before 快照，供审计与冲突检查。"""
    init_db()
    if role is not None and role not in ROLES:
        return None
    with _conn() as conn:
        row = _exec(conn, "SELECT id, username, role, is_active FROM users WHERE id = :uid",
                    {"uid": user_id}).fetchone()
        if row is None:
            return None
        before = dict(row._mapping)
        if role is not None:
            _exec(conn, "UPDATE users SET role = :r WHERE id = :uid", {"r": role, "uid": user_id})
            if role == "admin":
                _exec(conn, "UPDATE users SET is_admin = 1 WHERE id = :uid", {"uid": user_id})
            elif role != "admin":
                _exec(conn, "UPDATE users SET is_admin = 0 WHERE id = :uid", {"uid": user_id})
        if is_active is not None:
            _exec(conn, "UPDATE users SET is_active = :a WHERE id = :uid",
                  {"a": 1 if is_active else 0, "uid": user_id})
        updated = _exec(conn, "SELECT id, username, role, is_active FROM users WHERE id = :uid",
                        {"uid": user_id}).fetchone()
        return {"before": before, "after": dict(updated._mapping)}


def count_active_admins() -> int:
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1").fetchone()
    return int(row[0])


def get_username(user_id: int) -> str:
    """按 id 取用户名（后台审计日志展示用）。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT username FROM users WHERE id = :uid", {"uid": user_id}).fetchone()
    return str(row[0]) if row else ""


# ---------------------------------------------------------------- 运营后台：房源覆盖与库存

OVERRIDE_FIELDS = (
    "title", "location", "price_per_night", "rating", "tags_json",
    "description", "max_guests", "bedrooms", "lat", "lng",
)


def _override_to_dict(row) -> dict:
    import json
    m = row._mapping
    out = {k: (m[k] if m[k] is not None else None) for k in OVERRIDE_FIELDS}
    out["listing_id"] = int(m["listing_id"])
    out["is_online"] = bool(m["is_online"])
    out["updated_by"] = int(m["updated_by"])
    out["updated_at"] = int(m["updated_at"])
    try:
        out["tags"] = json.loads(out["tags_json"]) if out["tags_json"] else None
    except (ValueError, TypeError):
        out["tags"] = None
    return out


def get_listing_overrides() -> dict[int, dict]:
    """批量取覆盖记录（seed 合并时一次查询，避免 N+1）。

    不调用 init_db()：seed 可能在 init_db 的旧订单回填过程中被访问，
    重入建表会造成 SQLite 写锁冲突；表尚未创建时按「无覆盖」处理。
    """
    try:
        with _conn() as conn:
            rows = _exec(conn, "SELECT * FROM listing_overrides").fetchall()
    except Exception:
        return {}
    return {int(r._mapping["listing_id"]): _override_to_dict(r) for r in rows}


def get_listing_override(listing_id: int) -> dict | None:
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT * FROM listing_overrides WHERE listing_id = :lid",
                    {"lid": listing_id}).fetchone()
    return _override_to_dict(row) if row else None


def upsert_listing_override(listing_id: int, fields: dict, actor_id: int = 0) -> dict:
    """写入房源字段覆盖；只接受白名单字段，空值不覆盖。返回完整覆盖记录。"""
    import json
    init_db()
    clean = {k: v for k, v in fields.items() if k in OVERRIDE_FIELDS and v is not None}
    if "tags" in fields and fields["tags"] is not None:
        clean["tags_json"] = json.dumps(fields["tags"], ensure_ascii=False)
    with _conn() as conn:
        exists = _exec(conn, "SELECT 1 FROM listing_overrides WHERE listing_id = :lid",
                       {"lid": listing_id}).fetchone()
        if not exists:
            _exec(conn, """
                INSERT INTO listing_overrides (listing_id, updated_by, updated_at)
                VALUES (:lid, :uid, :ts)
            """, {"lid": listing_id, "uid": actor_id, "ts": time.time_ns()})
        if clean:
            sets = ", ".join("%s = :%s" % (k, k) for k in clean)
            _exec(conn, "UPDATE listing_overrides SET " + sets +
                  ", updated_by = :uid, updated_at = :ts WHERE listing_id = :lid",
                  {**clean, "uid": actor_id, "ts": time.time_ns(), "lid": listing_id})
        else:
            _exec(conn, "UPDATE listing_overrides SET updated_by = :uid, updated_at = :ts WHERE listing_id = :lid",
                  {"uid": actor_id, "ts": time.time_ns(), "lid": listing_id})
        row = _exec(conn, "SELECT * FROM listing_overrides WHERE listing_id = :lid",
                    {"lid": listing_id}).fetchone()
    return _override_to_dict(row)


def set_listing_online(listing_id: int, online: bool, actor_id: int = 0) -> dict | None:
    """上下架；无覆盖记录时按上架默认值建一行。"""
    init_db()
    with _conn() as conn:
        exists = _exec(conn, "SELECT 1 FROM listing_overrides WHERE listing_id = :lid",
                       {"lid": listing_id}).fetchone()
        if not exists:
            _exec(conn, """
                INSERT INTO listing_overrides (listing_id, is_online, updated_by, updated_at)
                VALUES (:lid, :on, :uid, :ts)
            """, {"lid": listing_id, "on": 1 if online else 0,
                  "uid": actor_id, "ts": time.time_ns()})
        else:
            _exec(conn, """
                UPDATE listing_overrides SET is_online = :on, updated_by = :uid, updated_at = :ts
                WHERE listing_id = :lid
            """, {"on": 1 if online else 0, "uid": actor_id,
                  "ts": time.time_ns(), "lid": listing_id})
        row = _exec(conn, "SELECT * FROM listing_overrides WHERE listing_id = :lid",
                    {"lid": listing_id}).fetchone()
    return _override_to_dict(row)


def get_inventory_admin(listing_id: int, start: date, end: date) -> list[dict]:
    """后台日历：逐日返回总容量/已占用/剩余，未建行按默认容量。"""
    init_db()
    days = []
    day = start
    while day < end:
        with _conn() as conn:
            row = _exec(conn, """
                SELECT total_rooms, booked_rooms FROM room_inventory
                WHERE listing_id = :lid AND stay_date = :d
            """, {"lid": listing_id, "d": _iso(day)}).fetchone()
        total = int(row[0]) if row else INITIAL_ROOMS
        booked = int(row[1]) if row else 0
        days.append({"date": _iso(day), "total_rooms": total,
                     "booked_rooms": booked, "remaining": max(0, total - booked)})
        day += timedelta(days=1)
    return days


def update_inventory_capacity(listing_id: int, days: list[date],
                             total_rooms: int, actor_id: int = 0) -> tuple[bool, str]:
    """批量调整某房源若干夜的总容量；不得低于已占用，按日期升序写入。"""
    init_db()
    if not days or not 1 <= total_rooms <= 50:
        return False, "容量须在 1~50 之间且至少选择一天"
    ordered = sorted(set(_iso(d) for d in days))
    with _conn() as conn:
        for day in ordered:
            row = _exec(conn, """
                SELECT booked_rooms FROM room_inventory
                WHERE listing_id = :lid AND stay_date = :d
            """, {"lid": listing_id, "d": day}).fetchone()
            booked = int(row[0]) if row else 0
            if booked > total_rooms:
                return False, "%s 已占用 %d 间，不能下调到 %d 间" % (day, booked, total_rooms)
        for day in ordered:
            _ensure_inventory_row(conn, listing_id, _as_date(day))
            _exec(conn, """
                UPDATE room_inventory SET total_rooms = :n
                WHERE listing_id = :lid AND stay_date = :d
            """, {"n": total_rooms, "lid": listing_id, "d": day})
    return True, ""


# ---------------------------------------------------------------- 运营后台：全局查询与代办

_VALID_ORDER_STATUSES = ORDER_STATUSES


def _ops_listings(include_offline: bool = False):
    """延迟导入 seed，避免 database <-> seed 循环依赖。"""
    from app.seed import resolve_listings
    return resolve_listings(include_offline=include_offline)


def _ns_to_day(ns) -> str:
    """纳秒（兼容早期秒级）时间戳 -> 北京时间自然日 ISO 字符串。"""
    try:
        v = int(ns or 0)
        return datetime.fromtimestamp(v / 1e9 if v > 1e12 else v, tz=LOCAL_TZ).date().isoformat()
    except Exception:
        return today_local().isoformat()


def _day_start_ns(day: str) -> int | None:
    """ISO 日期 -> 北京时间当日 0 点的纳秒时间戳；无法解析返回 None。"""
    try:
        d = date.fromisoformat(str(day))
    except (TypeError, ValueError):
        return None
    return int(datetime(d.year, d.month, d.day, tzinfo=LOCAL_TZ).timestamp()) * 1_000_000_000


def _ns_to_iso(ns) -> str:
    try:
        v = int(ns or 0)
        return datetime.fromtimestamp(v / 1e9 if v > 1e12 else v, tz=LOCAL_TZ).isoformat()
    except Exception:
        return ""


def _usernames_from_conn(conn) -> dict[str, str]:
    """在已有事务内取 client_id -> 用户名映射，避免为映射单独开连接。"""
    rows = _exec(conn, "SELECT id, username FROM users").fetchall()
    return {"u_" + str(r[0]): str(r[1]) for r in rows}


def _usernames() -> dict[str, str]:
    """client_id -> 用户名映射；游客/历史身份显示原标识。"""
    init_db()
    with _conn() as conn:
        return _usernames_from_conn(conn)


def admin_overview() -> dict:
    """核心运营指标；先触发惰性状态扫描保证口径与用户侧一致。"""
    expire_stale_bookings()
    with _conn() as conn:
        def scalar(sql, params=None):
            return int(_exec(conn, sql, params or {}).fetchone()[0])
        by_status = {
            str(r[0]): {"count": int(r[1]), "amount": int(r[2] or 0)}
            for r in _exec(conn, "SELECT status, COUNT(*), COALESCE(SUM(total_price), 0) "
                                   "FROM bookings GROUP BY status").fetchall()
        }
        revenue = scalar("SELECT COALESCE(SUM(total_price), 0) FROM bookings "
                         "WHERE status NOT IN ('cancelled', 'pending_payment', 'no_show')")
        refund_fen = scalar("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'refunded'")
        pay_by_status = {
            str(r[0]): int(r[1]) for r in
            _exec(conn, "SELECT status, COUNT(*) FROM payments GROUP BY status").fetchall()
        }
        out = {
            "users": scalar("SELECT COUNT(*) FROM users"),
            "active_users": scalar("SELECT COUNT(*) FROM users WHERE is_active = 1"),
            "listings": len(_ops_listings(True)),
            "online_listings": len(_ops_listings(False)),
            "orders": sum(v["count"] for v in by_status.values()),
            "orders_by_status": by_status,
            "pending_payment": by_status.get("pending_payment", {}).get("count", 0),
            "checked_in": by_status.get("checked_in", {}).get("count", 0),
            "revenue": revenue,
            "refund_amount": refund_fen / 100,
            "net_revenue": revenue - refund_fen / 100,
            "images": scalar("SELECT COUNT(*) FROM listing_images"),
            "feedback": scalar("SELECT COUNT(*) FROM feedback"),
            "chat_sessions": scalar("SELECT COUNT(*) FROM chat_sessions"),
            "chat_messages": scalar("SELECT COUNT(*) FROM chat_messages"),
            "payments_by_status": pay_by_status,
        }
    out["avg_order_value"] = round(
        out["revenue"] / max(1, out["orders"] - out["pending_payment"]
                             - by_status.get("cancelled", {}).get("count", 0)
                             - by_status.get("no_show", {}).get("count", 0)), 2
    )
    return out


def admin_trends(days: int = 14) -> list[dict]:
    """每日新增订单/支付成功/取消/营收（按北京时间自然日分组）。"""
    expire_unpaid_bookings()
    today = today_local()
    start = today - timedelta(days=max(1, min(days, 90)) - 1)
    out = {_iso(start + timedelta(days=i)): {
        "date": _iso(start + timedelta(days=i)), "orders": 0, "paid": 0,
        "cancelled": 0, "revenue": 0,
    } for i in range((today - start).days + 1)}
    with _conn() as conn:
        rows = _exec(conn, "SELECT created_at, status, total_price, cancelled_at "
                           "FROM bookings").fetchall()
        for r in rows:
            m = r._mapping
            day = _ns_to_day(m["created_at"])
            if day in out:
                out[day]["orders"] += 1
                if str(m["status"]) not in ("cancelled", "pending_payment", "no_show"):
                    out[day]["revenue"] += int(m["total_price"] or 0)
            if str(m["status"]) == "cancelled":
                cday = _ns_to_day(m["cancelled_at"])
                if cday in out:
                    out[cday]["cancelled"] += 1
        pays = _exec(conn, "SELECT paid_at FROM payments WHERE paid_at IS NOT NULL").fetchall()
        for r in pays:
            day = _ns_to_day(r[0])
            if day in out:
                out[day]["paid"] += 1
    return list(out.values())


def admin_alerts() -> dict:
    """运营待办：即将超时、今日入住、待退房、售罄日期、异常支付。"""
    expire_stale_bookings()
    now = time.time_ns()
    soon = now + 60 * 60 * 1_000_000_000
    today = today_local().isoformat()
    with _conn() as conn:
        expiring = _exec(conn, """
            SELECT id, code, client_id, hold_expires_at FROM bookings
            WHERE status = 'pending_payment' AND hold_expires_at <= :soon
            ORDER BY hold_expires_at ASC LIMIT 20
        """, {"soon": soon}).fetchall()
        arrivals = _exec(conn, """
            SELECT id, code, client_id, check_in, check_out FROM bookings
            WHERE status = 'confirmed' AND check_in = :d ORDER BY id ASC LIMIT 20
        """, {"d": today}).fetchall()
        departures = _exec(conn, """
            SELECT id, code, client_id, check_out FROM bookings
            WHERE status = 'checked_in' AND check_out <= :d ORDER BY check_out ASC LIMIT 20
        """, {"d": today}).fetchall()
        sold_out = _exec(conn, """
            SELECT listing_id, stay_date, total_rooms, booked_rooms FROM room_inventory
            WHERE booked_rooms >= total_rooms AND stay_date >= :d
            ORDER BY stay_date ASC LIMIT 20
        """, {"d": today}).fetchall()
        bad_pay = _exec(conn, """
            SELECT payment_no, booking_id, status, amount FROM payments
            WHERE status IN ('failed', 'refund_pending') ORDER BY id DESC LIMIT 20
        """).fetchall()
        names = _usernames_from_conn(conn)
    def named(rows):
        return [{**dict(r._mapping), "username": names.get(str(r._mapping["client_id"]),
                                                          str(r._mapping["client_id"]))}
                for r in rows]
    return {
        "expiring": named(expiring),
        "arrivals": named(arrivals),
        "departures": named(departures),
        "sold_out": [dict(r._mapping) for r in sold_out],
        "abnormal_payments": [dict(r._mapping) for r in bad_pay],
    }


def admin_list_orders(limit: int = 20, offset: int = 0, status: str = "",
                      listing_id: int | None = None, keyword: str = "",
                      date_from: str = "", date_to: str = "",
                      payment_status: str = "") -> tuple[int, list[dict]]:
    """跨用户订单列表：筛选在服务端完成，附带用户名与房源标题。"""
    expire_stale_bookings()
    titles = {item.id: item.title for item in _ops_listings(True)}
    where, params = [], {}
    if status:
        where.append("b.status = :st")
        params["st"] = status
    if listing_id is not None:
        where.append("b.listing_id = :lid")
        params["lid"] = listing_id
    if payment_status:
        where.append("COALESCE(p.status, '') = :pst")
        params["pst"] = payment_status
    created_ns = ("(CASE WHEN b.created_at > 1000000000000 "
                  "THEN b.created_at ELSE b.created_at * 1000000000 END)")
    if date_from:
        start = _day_start_ns(date_from)
        if start is not None:
            where.append(created_ns + " >= :df")
            params["df"] = start
    if date_to:
        end = _day_start_ns(date_to)
        if end is not None:
            where.append(created_ns + " < :dt")
            params["dt"] = end + 86400 * 1_000_000_000
    kw = keyword.strip().lower()
    if kw:
        where.append("(LOWER(COALESCE(u.username, b.client_id)) LIKE :kw "
                     "OR LOWER(COALESCE(b.code, '')) LIKE :kw)")
        params["kw"] = "%" + kw + "%"
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    lim = max(1, min(limit, 100))
    off = max(0, offset)
    from_sql = ("FROM bookings b LEFT JOIN payments p ON p.booking_id = b.id "
                "LEFT JOIN users u ON 'u_' || CAST(u.id AS TEXT) = b.client_id")
    with _conn() as conn:
        total = int(_exec(conn, "SELECT COUNT(*) " + from_sql + clause, params).fetchone()[0])
        rows = _exec(conn, _PAYMENT_SELECT + " LEFT JOIN users u "
                     "ON 'u_' || CAST(u.id AS TEXT) = b.client_id" + clause +
                     " ORDER BY b.created_at DESC, b.id DESC LIMIT :lim OFFSET :off",
                     {**params, "lim": lim, "off": off}).fetchall()
        names = _usernames_from_conn(conn)
    out = []
    for r in rows:
        m = dict(r._mapping)
        cid = str(m["client_id"])
        m["username"] = names.get(cid, cid)
        m["listing_title"] = titles.get(int(m["listing_id"]), "房源已下架")
        m["created_day"] = _ns_to_day(m["created_at"])
        m["created_at_iso"] = _ns_to_iso(m["created_at"])
        out.append(m)
    return total, out


def admin_order_detail(order_id: int) -> dict | None:
    """订单详情：状态时间线 + 支付事件 + 占用夜晚，无归属限制。"""
    expire_stale_bookings()
    with _conn() as conn:
        row = _exec(conn, _PAYMENT_SELECT + " WHERE b.id = :id", {"id": order_id}).fetchone()
        if row is None:
            return None
        data = dict(row._mapping)
        events = _exec(conn, "SELECT * FROM booking_events WHERE booking_id = :bid ORDER BY id ASC",
                       {"bid": order_id}).fetchall()
        nights = _exec(conn, "SELECT stay_date, rooms FROM booking_nights "
                             "WHERE booking_id = :bid ORDER BY stay_date ASC",
                       {"bid": order_id}).fetchall()
        pay = _exec(conn, "SELECT id FROM payments WHERE booking_id = :bid",
                    {"bid": order_id}).fetchone()
        pevents = []
        if pay:
            pevents = _exec(conn, "SELECT * FROM payment_events WHERE payment_id = :pid ORDER BY id ASC",
                            {"pid": int(pay[0])}).fetchall()
    names = _usernames()
    data["username"] = names.get(str(data["client_id"]), str(data["client_id"]))
    data["created_at_iso"] = _ns_to_iso(data["created_at"])
    data["events"] = [dict(e._mapping) for e in events]
    data["payment_events"] = [dict(e._mapping) for e in pevents]
    data["nights"] = [dict(n._mapping) for n in nights]
    return data


def admin_order_action(order_id: int, action: str, actor: str = "") -> tuple[bool, dict]:
    """管理员代办：复用用户侧同一状态机与事务，仅在事件中记录真实操作人。"""
    with _conn() as conn:
        row = _exec(conn, "SELECT client_id FROM bookings WHERE id = :id",
                    {"id": order_id}).fetchone()
    if row is None:
        return False, {"code": "NOT_FOUND", "message": "订单不存在", "status": 404}
    cid = str(row[0])
    kw = {"acting_as_admin": True, "actor": actor or "admin"}
    if action == "check_in":
        return check_in_booking(order_id, cid, **kw)
    if action == "check_out":
        return check_out_booking(order_id, cid, **kw)
    if action == "cancel":
        return cancel_booking(order_id, cid, reason="管理员代办取消", **kw)
    if action == "refund":
        return admin_force_refund(order_id, actor or "admin")
    return False, {"code": "BAD_ACTION", "message": "不支持的操作", "status": 422}


def admin_force_refund(order_id: int, actor: str = "admin") -> tuple[bool, dict]:
    """异常单强制退款：confirmed 走取消（含释放库存），其余仅把 paid 支付单退款。"""
    with _conn() as conn:
        row = _exec(conn, "SELECT status, client_id FROM bookings WHERE id = :id",
                    {"id": order_id}).fetchone()
    if row is None:
        return False, {"code": "NOT_FOUND", "message": "订单不存在", "status": 404}
    if str(row[0]) == "confirmed":
        return cancel_booking(order_id, str(row[1]), reason="管理员强制退款",
                              acting_as_admin=True, actor=actor)
    ok, data = False, {"code": "NOT_REFUNDABLE", "message": "该订单没有可退的已支付款项", "status": 409}
    engine = _get_engine()
    with engine.begin() as conn:
        pay = conn.execute(text("SELECT * FROM payments WHERE booking_id = :bid"),
                           {"bid": order_id}).fetchone()
        if pay is None or str(pay._mapping["status"]) != "paid":
            return False, data
        now = time.time_ns()
        cur = conn.execute(text("""
            UPDATE payments SET status = 'refunded', refunded_at = :ts, updated_at = :ts
            WHERE id = :pid AND status = 'paid'
        """), {"ts": now, "pid": int(pay._mapping["id"])})
        if cur.rowcount == 1:
            _insert_payment_event(conn, int(pay._mapping["id"]), "refund",
                                  "管理员强制退款（%s）" % actor, now)
            ok = True
            data = {"status": "refunded", "id": order_id,
                    "refund_amount": int(pay._mapping["amount"]) / 100}
    return ok, data


def admin_list_payments(limit: int = 20, offset: int = 0, status: str = "",
                        keyword: str = "") -> tuple[int, list[dict]]:
    """支付单流水（金额同时给出分与元）。"""
    init_db()
    where, params = [], {}
    if status:
        where.append("p.status = :st")
        params["st"] = status
    kw = keyword.strip().lower()
    if kw:
        where.append("(LOWER(COALESCE(p.payment_no, '')) LIKE :kw "
                     "OR LOWER(COALESCE(b.code, '')) LIKE :kw)")
        params["kw"] = "%" + kw + "%"
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    lim = max(1, min(limit, 100))
    off = max(0, offset)
    with _conn() as conn:
        total = int(_exec(conn, "SELECT COUNT(*) FROM payments p "
                                "LEFT JOIN bookings b ON b.id = p.booking_id" + clause,
                          params).fetchone()[0])
        rows = _exec(conn, """
            SELECT p.*, b.code AS booking_code, b.client_id, b.status AS booking_status
            FROM payments p LEFT JOIN bookings b ON b.id = p.booking_id
        """ + clause + " ORDER BY p.id DESC LIMIT :lim OFFSET :off",
            {**params, "lim": lim, "off": off}).fetchall()
    out = []
    for r in rows:
        m = dict(r._mapping)
        m["amount_yuan"] = int(m["amount"] or 0) / 100
        m["created_at_iso"] = _ns_to_iso(m.get("created_at"))
        out.append(m)
    return total, out


def admin_finance_summary() -> dict:
    """财务汇总：营收、退款、净收入、客单价与订单状态分布。"""
    ov = admin_overview()
    with _conn() as conn:
        dist = {str(r[0]): int(r[1]) for r in
                _exec(conn, "SELECT status, COUNT(*) FROM payments GROUP BY status").fetchall()}
    valid = ov["orders"] - ov["pending_payment"] - ov["orders_by_status"].get("cancelled", {}).get("count", 0) \
        - ov["orders_by_status"].get("no_show", {}).get("count", 0)
    return {
        "revenue": ov["revenue"], "refund_amount": ov["refund_amount"],
        "net_revenue": ov["net_revenue"],
        "valid_orders": valid,
        "avg_order_value": round(ov["revenue"] / max(1, valid), 2),
        "orders_by_status": ov["orders_by_status"],
        "payments_by_status": dist,
    }


def admin_list_feedback(limit: int = 50, offset: int = 0) -> tuple[int, list[dict]]:
    """全用户反馈只读视图。"""
    init_db()
    lim = max(1, min(limit, 100))
    off = max(0, offset)
    with _conn() as conn:
        total = int(_exec(conn, "SELECT COUNT(*) FROM feedback").fetchone()[0])
        rows = _exec(conn, "SELECT * FROM feedback ORDER BY updated_at DESC, id DESC "
                           "LIMIT :lim OFFSET :off", {"lim": lim, "off": off}).fetchall()
        names = _usernames_from_conn(conn)
    out = []
    for r in rows:
        m = dict(r._mapping)
        m["username"] = names.get(str(m["client_id"]), str(m["client_id"]))
        m["updated_at_iso"] = _ns_to_iso(m["updated_at"])
        out.append(m)
    return total, out


def admin_list_chat_sessions(limit: int = 50, offset: int = 0) -> tuple[int, list[dict]]:
    """客服会话只读视图（含消息数）。"""
    init_db()
    lim = max(1, min(limit, 100))
    off = max(0, offset)
    with _conn() as conn:
        total = int(_exec(conn, "SELECT COUNT(*) FROM chat_sessions").fetchone()[0])
        rows = _exec(conn, """
            SELECT s.id, s.client_id, s.created_at,
                   (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count
            FROM chat_sessions s ORDER BY s.created_at DESC, s.id DESC
            LIMIT :lim OFFSET :off
        """, {"lim": lim, "off": off}).fetchall()
        names = _usernames_from_conn(conn)
    out = []
    for r in rows:
        m = dict(r._mapping)
        m["username"] = names.get(str(m["client_id"]), str(m["client_id"]))
        m["created_at_iso"] = _ns_to_iso(m["created_at"])
        out.append(m)
    return total, out


def admin_chat_messages(session_id: str, limit: int = 100) -> list[dict]:
    """单个客服会话的消息（只读）。"""
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT id, session_id, role, content, created_at FROM chat_messages
            WHERE session_id = :sid ORDER BY id ASC LIMIT :lim
        """, {"sid": session_id, "lim": limit}).fetchall()
    out = []
    for r in rows:
        m = dict(r._mapping)
        m["created_at_iso"] = _ns_to_iso(m["created_at"])
        out.append(m)
    return out


# ---------------------------------------------------------------- 即时通讯（IM）数据层


def _im_now() -> int:
    return time.time_ns()


def _im_conv_dict(row, last_message: str = "", username: str = "") -> dict:
    m = row._mapping
    return {
        "id": str(m["id"]),
        "client_id": str(m["client_id"]),
        "user_id": int(m["user_id"]) if m["user_id"] is not None else None,
        "username": username,
        "subject": str(m["subject"] or ""),
        "status": str(m["status"]),
        "assigned_to": int(m["assigned_to"]) if m["assigned_to"] is not None else None,
        "last_message_at": int(m["last_message_at"] or 0),
        "unread_user": int(m["unread_user"] or 0),
        "unread_agent": int(m["unread_agent"] or 0),
        "created_at": int(m["created_at"] or 0),
        "closed_at": int(m["closed_at"]) if m["closed_at"] is not None else None,
        "last_message": last_message,
    }


def _im_msg_dict(row) -> dict:
    m = row._mapping
    return {
        "id": int(m["id"]),
        "conversation_id": str(m["conversation_id"]),
        "sender_type": str(m["sender_type"]),
        "sender_id": str(m["sender_id"] or ""),
        "content": str(m["content"]),
        "client_msg_id": str(m["client_msg_id"] or ""),
        "created_at": int(m["created_at"] or 0),
        "read_at": int(m["read_at"]) if m["read_at"] is not None else None,
    }


def _im_last_message(conn, conv_id: str) -> str:
    row = _exec(conn, """
        SELECT content FROM im_messages WHERE conversation_id = :c ORDER BY id DESC LIMIT 1
    """, {"c": conv_id}).fetchone()
    return str(row[0])[:200] if row else ""


def _im_last_messages(conn, conv_ids: list[str]) -> dict[str, str]:
    """批量取多个会话的最后一条消息内容（最多 200 字），一次 SQL 避免 N+1。"""
    ids = list(dict.fromkeys(str(c) for c in conv_ids))
    if not ids:
        return {}
    placeholders = ",".join(":c%d" % i for i in range(len(ids)))
    params = {"c%d" % i: cid for i, cid in enumerate(ids)}
    rows = _exec(conn, """
        SELECT m.conversation_id, m.content
        FROM im_messages m
        JOIN (
            SELECT conversation_id, MAX(id) AS last_id
            FROM im_messages WHERE conversation_id IN (%s)
            GROUP BY conversation_id
        ) x ON m.id = x.last_id
    """ % placeholders, params).fetchall()
    return {str(row[0]): str(row[1])[:200] for row in rows}


def im_get_conversation(conv_id: str, username: str = "") -> dict | None:
    """按会话 id 取会话（含最后一条消息预览）。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT * FROM im_conversations WHERE id = :i", {"i": conv_id}).fetchone()
        if row is None:
            return None
        return _im_conv_dict(row, _im_last_message(conn, conv_id), username)


def im_get_conversation_by_client(client_id: str) -> dict | None:
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT * FROM im_conversations WHERE client_id = :c", {"c": client_id}).fetchone()
        return _im_conv_dict(row, _im_last_message(conn, str(row._mapping["id"]))) if row else None


def im_get_or_create_conversation(client_id: str, user_id: int | None = None,
                                  subject: str = "") -> dict:
    """固定会话：每位用户只有一个；并发下靠唯一索引 + ON CONFLICT DO NOTHING 保证。"""
    import uuid
    init_db()
    conv_id = "im_" + uuid.uuid4().hex
    now = _im_now()
    with _conn() as conn:
        _exec(conn, """
            INSERT INTO im_conversations (id, client_id, user_id, subject, status, created_at)
            VALUES (:i, :c, :u, :s, 'open', :ts)
            ON CONFLICT (client_id) DO NOTHING
        """, {"i": conv_id, "c": client_id, "u": user_id, "s": subject[:200], "ts": now})
        row = _exec(conn, "SELECT * FROM im_conversations WHERE client_id = :c", {"c": client_id}).fetchone()
        return _im_conv_dict(row, _im_last_message(conn, str(row._mapping["id"])))


def im_list_messages(conv_id: str, after_id: int = 0, limit: int = 50) -> list[dict]:
    """增量拉取消息：after_id 用于断线补齐，limit 上限 200。"""
    init_db()
    limit = max(1, min(200, int(limit)))
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT * FROM im_messages WHERE conversation_id = :c AND id > :a
            ORDER BY id ASC LIMIT :lim
        """, {"c": conv_id, "a": int(after_id), "lim": limit}).fetchall()
    return [_im_msg_dict(row) for row in rows]


def im_append_message(conv_id: str, sender_type: str, sender_id: str,
                      content: str, client_msg_id: str = "") -> tuple[dict | None, bool]:
    """先落库再广播。返回 (消息, 是否新写入)；重复 client_msg_id 幂等返回 False。

    关闭的会话收到新消息自动重开为 pending（等待客服接单）。
    """
    init_db()
    now = _im_now()
    with _conn() as conn:
        conv = _exec(conn, "SELECT * FROM im_conversations WHERE id = :i", {"i": conv_id}).fetchone()
        if conv is None:
            return None, False
        if client_msg_id:
            old = _exec(conn, """
                SELECT * FROM im_messages
                WHERE conversation_id = :c AND sender_id = :s AND client_msg_id = :m
            """, {"c": conv_id, "s": sender_id, "m": client_msg_id}).fetchone()
            if old is not None:
                return _im_msg_dict(old), False
        unread_col = "unread_agent" if sender_type == "user" else (
            "unread_user" if sender_type == "agent" else ""
        )
        try:
            res = _exec(conn, """
                INSERT INTO im_messages
                    (conversation_id, sender_type, sender_id, content, client_msg_id, created_at)
                VALUES (:c, :t, :s, :x, :m, :ts) RETURNING id
            """, {"c": conv_id, "t": sender_type, "s": sender_id, "x": content,
                  "m": client_msg_id, "ts": now})
            msg_id = int(res.fetchone()[0])
        except IntegrityError:
            # 并发下同一 client_msg_id 已被另一请求写入：回读原消息
            old = _exec(conn, """
                SELECT * FROM im_messages
                WHERE conversation_id = :c AND sender_id = :s AND client_msg_id = :m
            """, {"c": conv_id, "s": sender_id, "m": client_msg_id}).fetchone()
            if old is not None:
                return _im_msg_dict(old), False
            raise
        status = str(conv._mapping["status"])
        if status == "closed":
            status = "pending"
        sets = ["status = :st", "last_message_at = :ts"]
        params: dict = {"st": status, "ts": now, "i": conv_id}
        if unread_col:
            sets.append(unread_col + " = " + unread_col + " + 1")
        if status != "closed":
            sets.append("closed_at = NULL")
        _exec(conn, "UPDATE im_conversations SET " + ", ".join(sets) + " WHERE id = :i", params)
        row = _exec(conn, "SELECT * FROM im_messages WHERE id = :id", {"id": msg_id}).fetchone()
        return _im_msg_dict(row), True


def im_mark_read(conv_id: str, reader: str, last_id: int = 0) -> dict | None:
    """已读回执：清本方未读并给对方消息打 read_at。reader 为 user / agent。"""
    init_db()
    now = _im_now()
    col = "unread_user" if reader == "user" else "unread_agent"
    opponent = "agent" if reader == "user" else "user"
    with _conn() as conn:
        conv = _exec(conn, "SELECT * FROM im_conversations WHERE id = :i", {"i": conv_id}).fetchone()
        if conv is None:
            return None
        _exec(conn, "UPDATE im_conversations SET " + col + " = 0 WHERE id = :i", {"i": conv_id})
        _exec(conn, """
            UPDATE im_messages SET read_at = :ts
            WHERE conversation_id = :c AND sender_type = :o AND read_at IS NULL AND id <= :last
        """, {"ts": now, "c": conv_id, "o": opponent, "last": int(last_id)})
        row = _exec(conn, "SELECT * FROM im_conversations WHERE id = :i", {"i": conv_id}).fetchone()
        return _im_conv_dict(row, _im_last_message(conn, conv_id))


def im_update_conversation(conv_id: str, *, status: str = "", assigned_to=None) -> dict | None:
    """后台接单/关闭：只改状态与指派人。"""
    init_db()
    now = _im_now()
    with _conn() as conn:
        row = _exec(conn, "SELECT * FROM im_conversations WHERE id = :i", {"i": conv_id}).fetchone()
        if row is None:
            return None
        sets, params = [], {"i": conv_id}
        if status:
            sets.append("status = :st")
            params["st"] = status
            sets.append("closed_at = :clos")
            params["clos"] = now if status == "closed" else None
        if assigned_to is not None:
            sets.append("assigned_to = :a")
            params["a"] = assigned_to
        if sets:
            _exec(conn, "UPDATE im_conversations SET " + ", ".join(sets) + " WHERE id = :i", params)
        row = _exec(conn, "SELECT * FROM im_conversations WHERE id = :i", {"i": conv_id}).fetchone()
        return _im_conv_dict(row, _im_last_message(conn, conv_id))


def im_admin_list_conversations(status: str = "", unread_only: bool = False,
                               limit: int = 100) -> list[dict]:
    """运营工作台会话列表：带用户名与最后一条消息预览，待回复优先。"""
    init_db()
    rows = []
    with _conn() as conn:
        sql = "SELECT * FROM im_conversations"
        where = []
        params: dict = {"lim": max(1, min(200, int(limit)))}
        if status:
            where.append("status = :st")
            params["st"] = status
        if unread_only:
            where.append("unread_agent > 0")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY last_message_at DESC, created_at DESC LIMIT :lim"
        convs = _exec(conn, sql, params).fetchall()
        users = {}
        for u in _exec(conn, "SELECT id, username FROM users").fetchall():
            users[int(u[0])] = str(u[1])
        last_messages = _im_last_messages(conn, [str(row._mapping["id"]) for row in convs])
        for row in convs:
            m = row._mapping
            uid = int(m["user_id"]) if m["user_id"] is not None else None
            rows.append(_im_conv_dict(
                row, last_messages.get(str(m["id"]), ""), users.get(uid, str(m["client_id"]))
            ))
    return rows


def im_issue_ticket(identity_json: str) -> tuple[str, int]:
    """一次性握手票据：随机串 + 过期秒级时间戳，不落长期 JWT。"""
    import secrets
    init_db()
    ticket = secrets.token_urlsafe(32)
    expires = int(time.time()) + IM_TICKET_TTL_SECONDS
    with _conn() as conn:
        _exec(conn, "INSERT INTO im_tickets (ticket, identity_json, expires_at) VALUES (:t, :j, :e)",
              {"t": ticket, "j": identity_json, "e": expires})
    return ticket, expires


def im_consume_ticket(ticket: str) -> str | None:
    """消费票据：条件 UPDATE 抢占，一次性且过期拒绝；返回 identity_json。"""
    init_db()
    now = int(time.time())
    with _conn() as conn:
        row = _exec(conn, "SELECT identity_json, expires_at, consumed FROM im_tickets WHERE ticket = :t",
                    {"t": ticket}).fetchone()
        if row is None or int(row[1] or 0) < now or int(row[2] or 0) != 0:
            return None
        res = _exec(conn, """
            UPDATE im_tickets SET consumed = 1
            WHERE ticket = :t AND consumed = 0 AND expires_at >= :now
        """, {"t": ticket, "now": now})
        if res.rowcount != 1:
            return None
        return str(row[0])



# ---------------------------------------------------------------- 移动端设备登记

MOBILE_PLATFORMS = ("android", "ios")


def register_device_token(client_id: str, user_id: int, platform: str, token: str,
                          app_version: str = "") -> dict:
    """登记/更新设备推送 token（同平台同 token 唯一）；本期只登记不下发。"""
    if platform not in MOBILE_PLATFORMS:
        raise ValueError("不支持的平台")
    token = str(token or "").strip()[:512]
    if len(token) < 8:
        raise ValueError("device token 无效")
    init_db()
    now = time.time_ns()
    with _conn() as conn:
        old = _exec(conn, """
            SELECT id FROM device_tokens WHERE platform = :p AND token = :t
        """, {"p": platform, "t": token}).fetchone()
        if old is None:
            _exec(conn, """
                INSERT INTO device_tokens
                    (user_id, client_id, platform, token, app_version, created_at, updated_at)
                VALUES (:u, :c, :p, :t, :v, :ts, :ts)
            """, {"u": user_id, "c": client_id, "p": platform, "t": token,
                  "v": str(app_version or "")[:40], "ts": now})
        else:
            _exec(conn, """
                UPDATE device_tokens SET user_id = :u, client_id = :c,
                    app_version = :v, updated_at = :ts WHERE id = :id
            """, {"u": user_id, "c": client_id, "v": str(app_version or "")[:40],
                  "ts": now, "id": int(old[0])})
    return {"platform": platform, "registered": True}


def unregister_device_token(platform: str, token: str) -> dict:
    """登出时解绑当前设备；不存在也按成功处理（幂等）。"""
    init_db()
    with _conn() as conn:
        _exec(conn, "DELETE FROM device_tokens WHERE platform = :p AND token = :t",
              {"p": platform, "t": token})
    return {"platform": platform, "unregistered": True}


def count_device_tokens() -> int:
    """统计已登记设备数（供 /api/mobile/config 展示，不泄露 token）。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, "SELECT COUNT(*) FROM device_tokens").fetchone()
    return int(row[0])
