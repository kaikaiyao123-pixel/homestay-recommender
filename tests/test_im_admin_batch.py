"""IM 运营工作台会话列表批量取最后消息守护测试。

原实现每条会话单独查一次 im_messages（最多 200 条会话 = 200 次查询）；
改为一次 JOIN MAX(id) 批量取回，最后一条消息内容与旧逐条查询一致。
"""

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database, images
from app.main import app

ADMIN_NAME = "imbatchadmin"
ADMIN_PWD = "admin-pass-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "imbatch.db")
    monkeypatch.setattr(database, "DATABASE_URL", "")
    monkeypatch.setattr(images, "UPLOAD_DIR", Path(tempfile.mkdtemp()) / "uploads")
    monkeypatch.setattr(database, "IM_HEARTBEAT_SECONDS", 3600)
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def test_admin_conversations_batches_last_message(client, monkeypatch):
    conv_ids = []
    for i in range(5):
        conv = database.im_get_or_create_conversation("client-%d" % i)
        for j in range(3):
            database.im_append_message(
                conv["id"], "user", "client-%d" % i,
                "msg-%d-%d" % (i, j), "m-%d-%d" % (i, j),
            )
        conv_ids.append(conv["id"])

    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    headers = {"Authorization": "Bearer " + r.json()["access_token"]}

    calls = []
    orig = database._exec

    def counting(conn, sql, params=None):
        s = " ".join(str(sql).split())
        if "im_messages" in s:
            calls.append(s[:80])
        return orig(conn, sql, params)

    monkeypatch.setattr(database, "_exec", counting)
    resp = client.get("/api/admin/im/conversations", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["count"] == 5
    by_id = {it["id"]: it for it in data["items"]}
    for i, cid in enumerate(conv_ids):
        assert by_id[cid]["last_message"] == "msg-%d-2" % i, "最后一条消息应取 id 最大者"
    assert len(calls) == 1, "会话列表应只发 1 条 im_messages 查询，实际 %d 条" % len(calls)
