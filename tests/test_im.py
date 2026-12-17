"""即时通讯测试：票据握手、Origin 白名单、消息幂等、实时广播、限流与权限矩阵。"""

import time
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import database, images
from app.main import app

ADMIN_NAME = "imadmin"
ADMIN_PWD = "admin-pass-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "im.db")
    monkeypatch.setattr(images, "UPLOAD_DIR", Path(tempfile.mkdtemp()) / "uploads")
    # 关掉心跳超时，避免测试等待期间收到服务端 ping 帧干扰帧计数
    monkeypatch.setattr(database, "IM_HEARTBEAT_SECONDS", 3600)
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def hdr(token):
    return {"Authorization": "Bearer " + token}


def user(client, name="alice"):
    r = client.post("/api/register", json={"username": name, "password": "password123"})
    assert r.status_code == 200, r.text
    return hdr(r.json()["access_token"])


def agent(client):
    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    return hdr(r.json()["access_token"])


def ticket(client, headers):
    r = client.post("/api/im/ticket", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def frames(ws, n):
    """精确读取 n 帧。TestClient 的 receive_json 阻塞且无超时，必须按服务端确定帧数读取。"""
    return [ws.receive_json() for _ in range(n)]


def of_type(items, kind):
    return [f for f in items if f.get("type") == kind]


def send(ws, conv, cmid, content, **extra):
    frame = {"type": "send", "conversation_id": conv, "client_msg_id": cmid, "content": content}
    frame.update(extra)
    ws.send_json(frame)


# ---------------------------------------------------------------- 票据与握手


def test_ticket_requires_login_and_is_single_use(client):
    assert client.post("/api/im/ticket").status_code == 401
    h = user(client)
    d = ticket(client, h)
    assert d["identity"]["is_agent"] is False
    assert d["conversation"]["client_id"] == d["identity"]["client_id"]
    assert client.get("/api/im/conversations", headers=h).json()["count"] == 1
    # 用户连接：hello + presence
    with client.websocket_connect("/api/im/ws?ticket=" + d["ticket"]) as ws:
        assert frames(ws, 2)[0]["type"] == "hello"
    # 票据一次性：第二次握手被拒绝（4401 凭证失效）
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/im/ws?ticket=" + d["ticket"]):
            pass
    assert exc.value.code == 4401


def test_bad_ticket_and_origin_guard(client, monkeypatch):
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/api/im/ws?ticket=forged"):
            pass
    assert e.value.code == 4401
    h = user(client)
    d = ticket(client, h)
    monkeypatch.setenv("CORS_ORIGINS", "http://allowed.example")
    with pytest.raises(WebSocketDisconnect) as e2:
        with client.websocket_connect(
            "/api/im/ws?ticket=" + d["ticket"], headers={"origin": "http://evil.example"}
        ):
            pass
    assert e2.value.code == 4403


def test_expired_ticket_rejected(client):
    h = user(client)
    d = ticket(client, h)
    with database._conn() as conn:
        database._exec(conn, "UPDATE im_tickets SET expires_at = :e WHERE ticket = :t",
                       {"e": int(time.time()) - 1, "t": d["ticket"]})
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/api/im/ws?ticket=" + d["ticket"]):
            pass
    assert e.value.code == 4401


def test_fixed_conversation_per_user(client):
    h = user(client)
    a = client.post("/api/im/conversations", headers=h).json()
    b = client.post("/api/im/conversations", headers=h).json()
    assert a["id"] == b["id"]
    c = client.post("/api/im/conversations", headers=user(client, "bob")).json()
    assert c["id"] != a["id"]


# ---------------------------------------------------------------- 消息可靠性


def test_ws_message_persists_then_broadcasts_and_is_idempotent(client):
    h = user(client)
    d = ticket(client, h)
    conv = d["conversation"]["id"]
    with client.websocket_connect("/api/im/ws?ticket=" + d["ticket"]) as ws:
        assert frames(ws, 2)[0]["type"] == "hello"     # hello + presence
        send(ws, conv, "cm-1", "你好")
        first = frames(ws, 3)                          # ack + message + conversation
        ack = of_type(first, "ack")[0]
        assert ack["id"] > 0 and ack["duplicate"] is False
        assert of_type(first, "message")[0]["message"]["content"] == "你好"
        send(ws, conv, "cm-1", "重复")
        second = frames(ws, 2)                         # ack(duplicate) + conversation
        assert of_type(second, "ack")[0]["duplicate"] is True
        assert of_type(second, "ack")[0]["id"] == ack["id"]
        assert not of_type(second, "message")
    items = client.get(f"/api/im/conversations/{conv}/messages", headers=h).json()["items"]
    assert len(items) == 1 and items[0]["content"] == "你好"
    assert client.get(f"/api/im/conversations/{conv}/messages?after_id={ack['id']}",
                      headers=h).json()["items"] == []


def test_after_id_increment_and_http_fallback(client):
    h = user(client)
    conv = client.post("/api/im/conversations", headers=h).json()["id"]
    r = client.post(f"/api/im/conversations/{conv}/message",
                    json={"content": "离线留言", "client_msg_id": "off-1"}, headers=h)
    assert r.status_code == 200 and r.json()["created"] is True
    first = client.get(f"/api/im/conversations/{conv}/messages", headers=h).json()["items"]
    assert [m["content"] for m in first] == ["离线留言"]
    assert client.post(f"/api/im/conversations/{conv}/message",
                       json={"content": "离线留言", "client_msg_id": "off-1"},
                       headers=h).json()["created"] is False
    assert client.post(f"/api/im/conversations/{conv}/message",
                       json={"content": "第二条", "client_msg_id": "off-2"}, headers=h).status_code == 200
    inc = client.get(f"/api/im/conversations/{conv}/messages?after_id={first[0]['id']}",
                     headers=h).json()["items"]
    assert [m["content"] for m in inc] == ["第二条"]


def test_invalid_content_and_rate_limit(client, monkeypatch):
    monkeypatch.setattr(database, "IM_RATE_LIMIT", 2)
    h = user(client)
    d = ticket(client, h)
    conv = d["conversation"]["id"]
    with client.websocket_connect("/api/im/ws?ticket=" + d["ticket"]) as ws:
        assert frames(ws, 2)[0]["type"] == "hello"
        send(ws, conv, "e1", "   ")
        assert frames(ws, 1)[0]["code"] == "EMPTY_CONTENT"
        send(ws, conv, "e2", "x" * 2001)
        assert frames(ws, 1)[0]["code"] == "TOO_LONG"
        for i in range(3):
            send(ws, conv, "r%d" % i, "消息%d" % i)
        got = frames(ws, 7)   # 前 2 条各 3 帧，第 3 条被限流 1 帧
        assert len(of_type(got, "ack")) == 2
        assert len(of_type(got, "message")) == 2
        assert of_type(got, "error")[0]["code"] == "RATE_LIMIT"
    assert len(client.get(f"/api/im/conversations/{conv}/messages", headers=h).json()["items"]) == 2


def test_user_cannot_join_others_conversation(client):
    alice, bob = user(client, "alice"), user(client, "bob")
    da, db = ticket(client, alice), ticket(client, bob)
    with client.websocket_connect("/api/im/ws?ticket=" + da["ticket"]) as ws:
        assert frames(ws, 2)[0]["type"] == "hello"
        # 伪造他人会话 id：服务端按票据绑定覆盖，仍只落在自己的会话
        send(ws, db["conversation"]["id"], "x1", "串号尝试")
        got = frames(ws, 3)
        assert of_type(got, "message")[0]["message"]["conversation_id"] == da["conversation"]["id"]
    assert client.get(f"/api/im/conversations/{db['conversation']['id']}/messages",
                      headers=alice).status_code == 404
    assert client.get(f"/api/im/conversations/{db['conversation']['id']}/messages",
                      headers=bob).json()["items"] == []


# ---------------------------------------------------------------- 双向实时


def test_user_agent_realtime_roundtrip(client):
    uh, ah = user(client), agent(client)
    du, da = ticket(client, uh), ticket(client, ah)
    conv = du["conversation"]["id"]
    with client.websocket_connect("/api/im/ws?ticket=" + du["ticket"]) as uws, \
         client.websocket_connect("/api/im/ws?ticket=" + da["ticket"] + "&conversation_id=" + conv) as aws:
        assert frames(uws, 2)[0]["type"] == "hello"
        assert frames(aws, 1)[0]["type"] == "hello"
        send(uws, conv, "u1", "请问可以加床吗")
        inbound = frames(aws, 2)     # 客服频道收到 message + conversation
        assert of_type(inbound, "message")[0]["message"]["content"] == "请问可以加床吗"
        assert of_type(frames(uws, 3), "ack")  # 用户侧 ack + message + conversation
        send(aws, conv, "a1", "可以的，已为您备注")
        assert of_type(frames(aws, 3), "ack")
        reply = of_type(frames(uws, 2), "message")
        assert reply[0]["message"]["content"] == "可以的，已为您备注"
        # 输入中与已读回执帧
        aws.send_json({"type": "typing", "conversation_id": conv})
        assert frames(uws, 1)[0]["from"] == "agent"
        uws.send_json({"type": "read", "conversation_id": conv, "last_id": 999})
        assert frames(uws, 1)[0]["type"] == "read"
        assert frames(aws, 1)[0]["reader"] == "user"
    convs = client.get("/api/admin/im/conversations", headers=ah).json()["items"]
    assert convs[0]["username"] == "alice" and convs[0]["last_message"] == "可以的，已为您备注"


def test_read_receipt_clears_unread(client):
    h = user(client)
    d = ticket(client, h)
    conv = d["conversation"]["id"]
    client.post(f"/api/im/conversations/{conv}/message",
                json={"content": "待回复", "client_msg_id": "r1"}, headers=h)
    assert client.get("/api/im/conversations", headers=h).json()["items"][0]["unread_agent"] == 1
    ah = agent(client)
    client.post(f"/api/im/conversations/{conv}/read", json={"last_id": 1}, headers=ah)
    r = client.post(f"/api/admin/im/conversations/{conv}/message",
                    json={"content": "已收到", "client_msg_id": "a1"}, headers=ah)
    assert r.status_code == 200 and r.json()["created"] is True
    assert client.get("/api/im/conversations", headers=h).json()["items"][0]["unread_user"] == 1
    client.post(f"/api/im/conversations/{conv}/read", json={"last_id": 2}, headers=h)
    assert client.get("/api/im/conversations", headers=h).json()["items"][0]["unread_user"] == 0


# ---------------------------------------------------------------- 运营后台与权限


def test_admin_workbench_permissions_and_audit(client):
    ah, uh = agent(client), user(client)
    conv = client.post("/api/im/conversations", headers=uh).json()["id"]
    assert client.get("/api/admin/im/conversations", headers=uh).status_code == 403
    assert client.get("/api/admin/im/conversations").status_code == 401
    assert client.get("/api/admin/im/conversations", headers=ah).json()["count"] == 1
    assert client.get(f"/api/admin/im/conversations/{conv}/messages", headers=ah).status_code == 200
    assert client.get("/api/admin/im/conversations?status=bogus", headers=ah).status_code == 422
    assert client.post(f"/api/admin/im/conversations/{conv}/assign", headers=ah).json()["status"] == "open"
    assert client.post(f"/api/admin/im/conversations/{conv}/close", headers=ah).json()["status"] == "closed"
    actions = [x["action"] for x in client.get("/api/admin/audit-log", headers=ah).json()["items"]]
    assert "im_assign" in actions and "im_close" in actions
    # 关闭后用户再发消息自动重开为待接单
    client.post(f"/api/im/conversations/{conv}/message",
                json={"content": "还有问题", "client_msg_id": "r2"}, headers=uh)
    assert client.get("/api/im/conversations", headers=uh).json()["items"][0]["status"] == "pending"


def test_viewer_readonly_and_operator_reply(client):
    ah = agent(client)
    vh = user(client, "viewer1")
    oh = user(client, "operator1")
    rows = client.get("/api/admin/users", headers=ah).json()["items"]
    uid_v = next(x["id"] for x in rows if x["username"] == "viewer1")
    uid_o = next(x["id"] for x in rows if x["username"] == "operator1")
    client.patch(f"/api/admin/users/{uid_v}", json={"role": "viewer"}, headers=ah)
    client.patch(f"/api/admin/users/{uid_o}", json={"role": "operator"}, headers=ah)
    conv = client.post("/api/im/conversations", headers=user(client, "guest1")).json()["id"]
    assert client.get("/api/admin/im/conversations", headers=vh).status_code == 200
    assert client.post(f"/api/admin/im/conversations/{conv}/assign", headers=vh).status_code == 403
    assert client.post(f"/api/admin/im/conversations/{conv}/message",
                       json={"content": "只读回复"}, headers=vh).status_code == 403
    assert client.post(f"/api/admin/im/conversations/{conv}/message",
                       json={"content": "运营回复"}, headers=oh).status_code == 200
    d = ticket(client, vh)
    with client.websocket_connect("/api/im/ws?ticket=" + d["ticket"] + "&conversation_id=" + conv) as ws:
        assert frames(ws, 1)[0]["type"] == "hello"
        send(ws, conv, "v1", "越权回复")
        assert frames(ws, 1)[0]["code"] == "FORBIDDEN"


def test_disabled_user_cannot_get_ticket(client):
    ah = agent(client)
    h = user(client, "to_disable")
    uid = next(x["id"] for x in client.get("/api/admin/users", headers=ah).json()["items"]
               if x["username"] == "to_disable")
    client.patch(f"/api/admin/users/{uid}", json={"is_active": False}, headers=ah)
    assert client.post("/api/im/ticket", headers=h).status_code == 401


def test_ai_assistant_unchanged_and_isolated(client):
    """IM 与智能客服会话/消息表完全隔离。"""
    h = user(client)
    conv = client.post("/api/im/conversations", headers=h).json()["id"]
    client.post(f"/api/im/conversations/{conv}/message",
                json={"content": "IM 消息", "client_msg_id": "im1"}, headers=h)
    r = client.post("/api/chat", json={"message": "推荐大理的湖景房", "client_id": "x"})
    assert r.status_code == 200, r.text
    assert r.json()["reply"]
    hist = client.get("/api/chat/history?session_id=" + r.json()["session_id"] + "&client_id=x")
    assert hist.status_code == 200
    assert all("IM 消息" not in m["content"] for m in hist.json().get("messages", []))
