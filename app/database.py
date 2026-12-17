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
ORDER_STATUSES = ("confirmed", "checked_in", "checked_out", "cancelled", "no_show")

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
                code = :code, updated_at = :ts
            WHERE id = :id
        """, {
            "ci": day.isoformat(),
            "co": (day + timedelta(days=1)).isoformat(),
            "p": price,
            "code": "LEGACY-{0:05d}".format(booking_id),
            "ts": created or time.time_ns(),
            "id": booking_id,
        })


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
        _backfill_legacy_bookings(conn)
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_bookings_code ON bookings(code)")
        _exec(conn, "CREATE UNIQUE INDEX IF NOT EXISTS idx_bookings_idem ON bookings(client_id, idempotency_key)")
        if _is_postgres():
            _migrate_postgres_timestamps(conn)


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
    from app.seed import load_listings

    init_db()
    day = day or today_local()
    with _conn() as conn:
        rows = _exec(conn, """
            SELECT listing_id, total_rooms, booked_rooms FROM room_inventory
            WHERE stay_date = :d
        """, {"d": _iso(day)}).fetchall()
    result = {item.id: INITIAL_ROOMS for item in load_listings()}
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
            result = conn.execute(text("""
                INSERT INTO bookings (
                    listing_id, client_id, created_at, check_in, check_out,
                    nights, rooms, guests, unit_price, total_price,
                    status, idempotency_key, updated_at
                ) VALUES (
                    :lid, :cid, :ts, :ci, :co,
                    :nights, :rooms, :guests, :unit, :total,
                    'confirmed', :key, :ts
                ) RETURNING id
            """), {
                "lid": listing_id, "cid": client_id, "ts": now,
                "ci": _iso(ci), "co": _iso(co), "nights": nights,
                "rooms": rooms, "guests": guests,
                "unit": unit_price, "total": total_price, "key": key,
            })
            booking_id = int(result.fetchone()[0])
            code = "BK{0}-{1:04d}".format(ci.strftime("%Y%m%d"), booking_id)
            conn.execute(text("UPDATE bookings SET code = :code WHERE id = :id"),
                         {"code": code, "id": booking_id})
            for day in days:
                conn.execute(text("""
                    INSERT INTO booking_nights (booking_id, listing_id, stay_date, rooms)
                    VALUES (:bid, :lid, :d, :r)
                """), {"bid": booking_id, "lid": listing_id, "d": _iso(day), "r": rooms})
            conn.execute(text("""
                INSERT INTO booking_events (booking_id, from_status, to_status, actor, note, created_at)
                VALUES (:bid, '', 'confirmed', :actor, :note, :ts)
            """), {"bid": booking_id, "actor": client_id, "note": "创建预订", "ts": now})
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


def _owned_booking(conn, booking_id: int, client_id: str):
    """取订单并校验归属；不存在或非本人统一返回 404（不暴露他人订单存在性）。"""
    row = conn.execute(text("SELECT * FROM bookings WHERE id = :id"), {"id": booking_id}).fetchone()
    if row is None or str(row._mapping["client_id"]) != str(client_id):
        raise _BookingFailure("NOT_FOUND", "订单不存在", 404)
    return row


def _status_error(status: str, action: str) -> str:
    messages = {
        "cancelled": "订单已取消",
        "checked_in": "订单已入住",
        "checked_out": "订单已退房",
        "no_show": "订单已逾期未入住",
    }
    return messages.get(status, f"当前状态（{status}）不可{action}")


def expire_no_shows() -> int:
    """逾期未入住自动关闭：confirmed 且今天 >= 离店日仍未入住 -> no_show 并释放库存。"""
    init_db()
    today = today_local()
    engine = _get_engine()
    expired = 0
    with engine.begin() as conn:
        if not _is_postgres():
            conn.exec_driver_sql("BEGIN IMMEDIATE")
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


def cancel_booking(booking_id: int, client_id: str, reason: str = "") -> tuple[bool, dict]:
    """取消订单：仅本人、仅待入住、入住日前可取消；回补全部占用夜晚。"""
    init_db()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = _owned_booking(conn, booking_id, client_id)
            status = str(row._mapping["status"])
            if status != "confirmed":
                raise _BookingFailure("INVALID_STATE", _status_error(status, "取消"), 409)
            ci = _as_date(row._mapping["check_in"])
            if not CANCEL_SAME_DAY and today_local() >= ci:
                raise _BookingFailure("CANCEL_DEADLINE", "入住当天及之后不可取消", 409)
            _release_nights(conn, booking_id)
            now = time.time_ns()
            conn.execute(text("""
                UPDATE bookings SET status = 'cancelled', cancelled_at = :ts,
                    cancel_reason = :r, updated_at = :ts WHERE id = :id
            """), {"ts": now, "r": reason or "", "id": booking_id})
            conn.execute(text("""
                INSERT INTO booking_events (booking_id, from_status, to_status, actor, note, created_at)
                VALUES (:bid, 'confirmed', 'cancelled', :actor, :note, :ts)
            """), {"bid": booking_id, "actor": client_id, "note": reason or "取消订单", "ts": now})
            updated = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                   {"id": booking_id}).fetchone()
            return True, _booking_to_dict(updated)
    except _BookingFailure as exc:
        return False, exc.payload


def check_in_booking(booking_id: int, client_id: str) -> tuple[bool, dict]:
    """办理入住：仅本人、待入住状态、入住日当天至离店日前。"""
    expire_no_shows()
    init_db()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = _owned_booking(conn, booking_id, client_id)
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
            """), {"bid": booking_id, "actor": client_id, "ts": now})
            updated = conn.execute(text("SELECT * FROM bookings WHERE id = :id"),
                                   {"id": booking_id}).fetchone()
            return True, _booking_to_dict(updated)
    except _BookingFailure as exc:
        return False, exc.payload


def check_out_booking(booking_id: int, client_id: str) -> tuple[bool, dict]:
    """办理退房：仅本人、已入住状态；支持提前退房并释放今天及之后的未住夜。"""
    init_db()
    engine = _get_engine()
    try:
        with engine.begin() as conn:
            if not _is_postgres():
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = _owned_booking(conn, booking_id, client_id)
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
            """), {"bid": booking_id, "actor": client_id, "note": note, "ts": now})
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
        "can_check_in": status == "confirmed" and ci <= today < co,
        "can_check_out": status == "checked_in",
        "can_cancel": status == "confirmed" and (CANCEL_SAME_DAY or today < ci),
    }


def list_orders(client_id: str, limit: int = 20, offset: int = 0, status: str = "") -> list[dict]:
    """查询指定身份的订单，按预订时间倒序、支持分页与状态筛选。"""
    init_db()
    sql = "SELECT * FROM bookings WHERE client_id = :cid"
    params: dict = {"cid": client_id, "lim": limit, "off": offset}
    if status:
        sql += " AND status = :st"
        params["st"] = status
    sql += " ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off"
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
    """有效订单数与累计消费：取消订单不计入，金额按订单快照 total_price 累加。"""
    init_db()
    with _conn() as conn:
        row = _exec(conn, """
            SELECT COUNT(*), COALESCE(SUM(total_price), 0)
            FROM bookings WHERE client_id = :cid AND status <> 'cancelled'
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
    """订单详情 + 状态事件时间线；非本人返回 404。"""
    init_db()
    with _conn() as conn:
        row = conn.execute(text("SELECT * FROM bookings WHERE id = :id"), {"id": booking_id}).fetchone()
        if row is None or str(row._mapping["client_id"]) != str(client_id):
            return False, {"code": "NOT_FOUND", "message": "订单不存在", "status": 404}
        events = conn.execute(text("""
            SELECT from_status, to_status, actor, note, created_at
            FROM booking_events WHERE booking_id = :bid ORDER BY id ASC
        """), {"bid": booking_id}).fetchall()
        data = _booking_to_dict(row)
        data["events"] = [dict(e._mapping) for e in events]
        return True, data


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
