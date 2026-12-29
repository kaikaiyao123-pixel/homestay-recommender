"""登录 token 滑动续期守护：/api/token/refresh 免密续期、安全闸门、网关分流与前端接入。"""
import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from app import auth, database
from app.main import app

ROOT = Path(__file__).resolve().parent.parent
REFRESH = "/api/token/refresh"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "refresh.db")
    with TestClient(app) as c:
        yield c


def _register(client, name="alice"):
    r = client.post("/api/register", json={"username": name, "password": "password123"})
    assert r.status_code == 200
    return r.json()


def _near_expiry_token(uid, remaining=3600):
    """构造签名有效、但临近过期的用户 token。"""
    now = int(time.time())
    return jwt.encode(
        {"uid": uid, "iat": now - 6 * 86400, "exp": now + remaining},
        auth.SECRET, algorithm=auth.ALGORITHM,
    )


def test_refresh_extends_expiry_without_password(client, monkeypatch):
    """有效 JWT 免密续期，exp 明显延长，新 token 可正常访问 /api/me。"""
    user = _register(client)
    old = _near_expiry_token(user["user_id"])
    # 确认刷新路径不触碰 PBKDF2 密码校验
    def _no_password(*args, **kwargs):
        raise AssertionError("刷新不应做密码哈希校验")
    monkeypatch.setattr(auth, "verify_password", _no_password)

    r = client.post(REFRESH, headers={"Authorization": "Bearer " + old})
    assert r.status_code == 200
    data = r.json()
    assert data["user_id"] == user["user_id"]
    assert data["role"] == user["role"]
    assert data["is_admin"] == user["is_admin"]
    assert data["token_type"] == "bearer"
    assert auth.token_expires_at(data["access_token"]) > auth.token_expires_at(old) + 86400
    assert client.get("/api/me", headers={"Authorization": "Bearer " + data["access_token"]}).status_code == 200


def test_refresh_rejects_missing_malformed_and_expired(client):
    """无凭证 / 格式错误 / 伪造 / 过期 / 游客凭证一律 401。"""
    assert client.post(REFRESH).status_code == 401
    assert client.post(REFRESH, headers={"Authorization": "Token abc"}).status_code == 401
    assert client.post(REFRESH, headers={"Authorization": "Bearer garbage"}).status_code == 401
    expired = jwt.encode(
        {"uid": 1, "iat": int(time.time()) - 100000, "exp": int(time.time()) - 10},
        auth.SECRET, algorithm=auth.ALGORITHM,
    )
    assert client.post(REFRESH, headers={"Authorization": "Bearer " + expired}).status_code == 401
    visitor = auth.issue_visitor_token(auth.new_visitor_id())
    assert client.post(REFRESH, headers={"Authorization": "Bearer " + visitor}).status_code == 401


def test_refresh_rejects_disabled_user(client):
    """停用用户即使 token 未过期也不得续期。"""
    user = _register(client)
    old = _near_expiry_token(user["user_id"])
    database.update_user_admin(user["user_id"], is_active=False)
    assert client.post(REFRESH, headers={"Authorization": "Bearer " + old}).status_code == 401


def test_refresh_ignores_body_client_id(client):
    """身份只由 Bearer token 决定，请求体不能越权指定他人身份。"""
    user = _register(client)
    old = _near_expiry_token(user["user_id"])
    r = client.post(REFRESH, json={"client_id": "u_99999"},
                    headers={"Authorization": "Bearer " + old})
    assert r.status_code == 200
    assert r.json()["user_id"] == user["user_id"]


def test_gateway_routes_token_to_user_svc():
    """网关把 /api/token 分流到 user_svc，与 /api/login 同域。"""
    cfg = (ROOT / "gateway" / "nginx.conf").read_text(encoding="utf-8")
    start = cfg.index("location /api/token")
    block = cfg[start:cfg.index("}", start) + 1]
    assert "proxy_pass http://user_svc" in block


def test_frontend_sliding_refresh_wired():
    """前端读取 JWT exp 并在临近过期时调 /api/token/refresh 静默续期。"""
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "function tokenRemainingSeconds(token)" in html
    assert "async function refreshTokenIfNeeded()" in html
    assert "fetch('/api/token/refresh', { method: 'POST', headers: authHeaders() })" in html
    assert "await refreshTokenIfNeeded();" in html
    assert "if (!token || tokenRemainingSeconds(token) > 86400) return;" in html


def test_token_refresh_reverse_injection():
    """反向注入：移除 bootstrap 中的续期调用后，前端守护断言必须变红。"""
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    broken = html.replace("await refreshTokenIfNeeded();", "", 1)
    assert broken != html
    assert "await refreshTokenIfNeeded();" not in broken
