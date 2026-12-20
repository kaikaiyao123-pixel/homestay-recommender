"""init_db 幂等 DDL 缓存的守护测试。

背景：生产 PG 下 init_db() 每次调用要跑 45 条 SQL（information_schema
introspection 约 21ms），是压测热路径的大头。优化后按数据库标识缓存
幂等 DDL，仅首次执行；但旧单回填与运行时配置加载必须每次执行。
本文件守护这三条不变量，防止后续改动把「不可缓存」部分误并入缓存。
"""

import sqlite3
import tempfile
from pathlib import Path

from app import database


def _isolate_db(monkeypatch, name="cache.db"):
    """切到独立临时库并重置引擎+缓存，避免测试间串库。"""
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / name)
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database._reset_engine()


def test_ddl_runs_once_then_cached(monkeypatch):
    """幂等 DDL 只在首次 init_db 执行，重复调用不再建表。"""
    _isolate_db(monkeypatch)

    calls = {"ddl": 0}
    orig_exec = database._exec

    def counting_exec(conn, sql, params=None):
        head = " ".join(str(sql).split()).upper()
        if head.startswith("CREATE TABLE") or head.startswith("CREATE INDEX") \
                or head.startswith("CREATE UNIQUE INDEX"):
            calls["ddl"] += 1
        return orig_exec(conn, sql, params)

    monkeypatch.setattr(database, "_exec", counting_exec)

    database.init_db()
    first = calls["ddl"]
    assert first > 20, "首次应执行建表 DDL"

    calls["ddl"] = 0
    for _ in range(5):
        database.init_db()
    assert calls["ddl"] == 0, "重复 init_db 不应再跑幂等 DDL"


def test_backfill_runs_every_call(monkeypatch):
    """旧单回填每次调用都执行——测试依赖两次 init_db 之间触发回填。"""
    _isolate_db(monkeypatch)

    calls = []
    orig = database._backfill_legacy_bookings

    def wrap(conn):
        calls.append(1)
        return orig(conn)

    monkeypatch.setattr(database, "_backfill_legacy_bookings", wrap)
    for _ in range(4):
        database.init_db()
    assert len(calls) == 4, "回填不可被缓存"


def test_runtime_settings_reloaded_every_call(monkeypatch):
    """后台运行时配置每次重载，后台改配置后无需重启进程。"""
    _isolate_db(monkeypatch)

    calls = []
    orig = database._load_runtime_settings

    def wrap(conn):
        calls.append(1)
        return orig(conn)

    monkeypatch.setattr(database, "_load_runtime_settings", wrap)
    for _ in range(3):
        database.init_db()
    assert len(calls) == 3, "配置加载不可被缓存"


def test_cache_keyed_by_db_identity(monkeypatch):
    """切换数据库标识后重新建表——测试 monkeypatch DB_PATH 不会串到旧库。"""
    monkeypatch.setattr(database, "DATABASE_URL", "")
    p1 = Path(tempfile.mkdtemp()) / "a.db"
    monkeypatch.setattr(database, "DB_PATH", p1)
    database._reset_engine()
    database.init_db()
    assert database._db_identity() == ("sqlite", str(p1))

    # 换到全新库，不手动建表；init_db 必须重新跑 DDL
    p2 = Path(tempfile.mkdtemp()) / "b.db"
    monkeypatch.setattr(database, "DB_PATH", p2)
    database.init_db()
    with sqlite3.connect(p2) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='bookings'"
        ).fetchone()[0]
    assert count == 1, "换库后必须重建表，不能用命中旧缓存"


def test_reset_engine_clears_schema_cache(monkeypatch):
    """_reset_engine 必须清掉 schema 缓存，测试切库语义才干净。"""
    _isolate_db(monkeypatch)
    database.init_db()
    assert database._db_identity() in database._schema_ready

    database._reset_engine()
    assert database._schema_ready == set(), "reset 后缓存应为空"
