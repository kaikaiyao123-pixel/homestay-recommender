"""JWT 认证核心与数据库用户操作测试。"""

import time

import jwt as jwt_lib
import pytest

from app import auth, database


def test_password_hash_uses_salt_and_is_not_plaintext():
    h1 = auth.hash_password("secret123")
    h2 = auth.hash_password("secret123")
    assert "secret123" not in h1
    assert h1 != h2, "相同密码不同盐，哈希应不同"
    assert ":" in h1


def test_verify_password_correct_and_wrong():
    stored = auth.hash_password("correct-horse")
    assert auth.verify_password("correct-horse", stored)
    assert not auth.verify_password("wrong", stored)
    assert not auth.verify_password("correct-horse", "malformed")


def test_token_roundtrip():
    token = auth.issue_token(42)
    assert auth.decode_token(token) == 42


def test_forged_token_rejected():
    forged = jwt_lib.encode(
        {"uid": 1}, "a-completely-different-key-32bytes-long", algorithm="HS256"
    )
    with pytest.raises(jwt_lib.InvalidTokenError):
        auth.decode_token(forged)


def test_database_integer_primary_key_uses_database_dialect(monkeypatch):
    monkeypatch.setattr(database, "DATABASE_URL", "")
    assert database._integer_primary_key() == "INTEGER PRIMARY KEY AUTOINCREMENT"

    monkeypatch.setattr(
        database,
        "DATABASE_URL",
        "postgresql+pg8000://homestay:secret@db:5432/homestay",
    )
    assert database._integer_primary_key() == "SERIAL PRIMARY KEY"


def test_postgres_timestamp_migration_alters_legacy_columns(monkeypatch):
    statements = []

    class Result:
        def fetchall(self):
            return [("bookings", "created_at"), ("feedback", "updated_at")]

    def fake_exec(conn, sql, params=None):
        statements.append(" ".join(sql.split()))
        return Result()

    monkeypatch.setattr(database, "_exec", fake_exec)
    database._migrate_postgres_timestamps(object())

    assert statements[0].startswith("SELECT table_name, column_name")
    assert statements[1:] == [
        "ALTER TABLE bookings ALTER COLUMN created_at TYPE BIGINT",
        "ALTER TABLE feedback ALTER COLUMN updated_at TYPE BIGINT",
    ]


def test_new_database_uses_bigint_for_nanosecond_timestamps(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_URL", "")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "timestamps.db")
    database.init_db()

    import sqlite3

    with sqlite3.connect(database.DB_PATH) as conn:
        timestamp_columns = {
            "users": "created_at",
            "feedback": "updated_at",
            "bookings": "created_at",
            "chat_sessions": "created_at",
            "chat_messages": "created_at",
        }
        for table, column in timestamp_columns.items():
            info = conn.execute("PRAGMA table_info(%s)" % table).fetchall()
            column_type = next(row[2] for row in info if row[1] == column)
            assert column_type == "BIGINT"


def test_expired_token_rejected():
    token = jwt_lib.encode(
        {"uid": 1, "exp": int(time.time()) - 10}, auth.SECRET, algorithm="HS256"
    )
    with pytest.raises(jwt_lib.InvalidTokenError):
        auth.decode_token(token)


def test_client_id_mapping():
    assert auth.client_id_for_user(7) == "u_7"


def test_create_user_and_duplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "auth.db")
    uid = database.create_user("alice", auth.hash_password("pw"))
    assert uid is not None and uid > 0
    assert database.create_user("alice", "x") is None, "用户名必须唯一"
    row = database.get_user_by_name("alice")
    assert row is not None and row[0] == uid
    assert database.get_user_by_name("nobody") is None
    assert database.user_exists(uid)


def test_migrate_guest_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "migrate.db")
    uid = database.create_user("bob", auth.hash_password("pw"))
    database.save_feedback(database.Feedback(
        listing_id=1, action="favorite", client_id="guest-abc"
    ))
    database.save_feedback(database.Feedback(
        listing_id=2, action="skip", client_id="guest-abc"
    ))
    moved = database.migrate_guest_feedback("guest-abc", uid)
    assert moved == 2
    assert database.load_feedback("guest-abc") == []
    assert len(database.load_feedback(f"u_{uid}")) == 2


def test_migrate_deduplicates_existing(tmp_path, monkeypatch):
    """迁移时若用户已有同房源反馈，去重且保持幂等唯一约束。"""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "dedup.db")
    uid = database.create_user("carol", auth.hash_password("pw"))
    database.save_feedback(database.Feedback(
        listing_id=1, action="favorite", client_id="guest-x"
    ))
    database.save_feedback(database.Feedback(
        listing_id=1, action="dislike", client_id=f"u_{uid}"
    ))
    database.migrate_guest_feedback("guest-x", uid)
    rows = database.load_feedback(f"u_{uid}")
    assert len(rows) == 1
    assert rows[0].action == "dislike", "以用户已有反馈为准，不被游客覆盖"


def test_production_rejects_dev_secret(monkeypatch):
    """生产环境禁止使用开发默认密钥，防止 token 被任意伪造。"""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr(auth, "SECRET", auth.DEV_SECRET)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        auth.require_secure_secret()


def test_production_allows_strong_secret(monkeypatch):
    """生产环境配置了强密钥时应正常放行。"""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr(auth, "SECRET", "a" * 64)
    auth.require_secure_secret()  # 不抛异常即通过


def test_development_allows_dev_secret(monkeypatch):
    """本地开发保留离线可用，不强制强密钥。"""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setattr(auth, "SECRET", auth.DEV_SECRET)
    auth.require_secure_secret()  # 不抛异常即通过


def test_visitor_token_cannot_pass_as_login_token():
    """游客凭证 scope=visitor，不能通过登录 token 校验。"""
    visitor_token = auth.issue_visitor_token(auth.new_visitor_id())
    with pytest.raises(jwt_lib.InvalidTokenError):
        auth.decode_token(visitor_token)
