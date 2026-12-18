"""角色路由端到端验收：真实 /api/me 返回 + 真实 homeForRole 映射 → 落地页。

验证的是"路由决策链路的真实输出"，而非源码字符串：
  1) 用独立库 + 真实管理员账号，注册用户并由管理员赋真实角色；
  2) 调真实 /api/me 拿到前端会读到的 role；
  3) 用 Node 执行真实的 config.js，把 role 喂给 homeForRole/isOpsRole 得到落地页；
  4) 断言四类角色的实际落地页符合设计，且越权回退目标正确。
"""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database, images
from app.main import app

ROOT = Path(__file__).parent.parent
CONFIG_JS = ROOT / "frontend" / "config.js"
ADMIN_NAME = "route_admin"
ADMIN_PWD = "route-admin-pass-123"


def _find_node():
    """跨平台定位 Node：优先 PATH，其次本机受管运行时；都没有则返回 None。"""
    found = shutil.which("node")
    if found:
        return found
    local = Path.home() / ".workbuddy-ai/binaries/node/versions/22.22.2-2/node.exe"
    return str(local) if local.exists() else None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "role.db")
    monkeypatch.setattr(images, "UPLOAD_DIR", Path(tempfile.mkdtemp()) / "uploads")
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def hdr(token):
    return {"Authorization": "Bearer " + token}


def login(client, name, pwd="password123"):
    r = client.post("/api/login", json={"username": name, "password": pwd})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def user_id(client, admin_headers, name):
    rows = client.get("/api/admin/users", headers=admin_headers).json()["items"]
    return next(x["id"] for x in rows if x["username"] == name)


def test_role_to_home_real_chain(client):
    node = _find_node()
    if not node:
        pytest.skip("未找到 Node 运行时，跳过 config.js 真实执行验收")
    admin_tok = login(client, ADMIN_NAME, ADMIN_PWD)
    assert client.get("/api/me", headers=hdr(admin_tok)).json()["role"] == "admin"
    ah = hdr(admin_tok)

    # 真实注册三类非管理员账号
    accounts = {}
    for role in ("user", "viewer", "operator"):
        uname = "route_" + role
        r = client.post("/api/register", json={"username": uname, "password": "password123"})
        assert r.status_code == 200, r.text
        accounts[role] = login(client, uname)
    accounts["admin"] = admin_tok

    # 管理员真实赋角色
    for role in ("viewer", "operator"):
        uid = user_id(client, ah, "route_" + role)
        resp = client.patch("/api/admin/users/%d" % uid, json={"role": role}, headers=ah)
        assert resp.status_code == 200, "赋角色失败: %s %s" % (role, resp.text)

    # 用 Node 加载真实 config.js，喂入真实 /api/me 的 role，得到落地页与运营判定
    roles = list(accounts.keys())
    probe = (
        "const fs=require('fs');global.window={};"
        "eval(fs.readFileSync(%s,'utf8'));"
        "const rows=%s.map(r=>({role:r,home:homeForRole(r),ops:isOpsRole(r)}));"
        "console.log(JSON.stringify(rows));"
    ) % (json.dumps(str(CONFIG_JS)), json.dumps(roles))
    r = subprocess.run([node, "-e", probe], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, "Node 执行失败: %s" % r.stderr
    rows = {x["role"]: x for x in json.loads(r.stdout.strip())}

    expected = {"user": "index.html", "viewer": "admin.html",
                "operator": "admin.html", "admin": "admin.html"}
    for role, tok in accounts.items():
        me = client.get("/api/me", headers=hdr(tok))
        assert me.status_code == 200, "%s 的 /api/me 失败" % role
        real_role = me.json().get("role")
        assert real_role == role, "角色不符: 期望 %s 实得 %s" % (role, real_role)
        assert rows[role]["home"] == expected[role], \
            "%s 落地页错误: %s" % (role, rows[role]["home"])
        assert rows[role]["ops"] == (role != "user"), "%s 运营判定错误" % role

    # 越权回退目标：运营角色回 admin.html，user 回 index.html
    assert rows["user"]["home"] == "index.html"
    assert all(rows[r]["home"] == "admin.html" for r in ("viewer", "operator", "admin"))
