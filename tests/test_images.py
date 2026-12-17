"""房源图片上传与管理后台测试：纯标准库校验、权限、封面/排序/删除、静态托管。"""

import struct
import tempfile
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database, images
from app.main import app

ADMIN_NAME = "imgadmin"
ADMIN_PWD = "admin-pass-123"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def make_png(w=8, h=8, color=(70, 130, 220)) -> bytes:
    """构造浏览器可渲染的真实 PNG。"""
    raw = b"".join(b"\x00" + bytes(color) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">II", w, h) + bytes([8, 2, 0, 0, 0]))
            + _chunk(b"IDAT", zlib.compress(raw))
            + _chunk(b"IEND", b""))


def make_jpeg(w=16, h=12) -> bytes:
    return (b"\xff\xd8\xff\xe0" + struct.pack(">H", 16)
            + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            + b"\xff\xc0" + struct.pack(">H", 11) + bytes([8])
            + struct.pack(">HH", h, w) + bytes([1, 1, 0]) + b"\xff\xd9")


def make_webp(w=640, h=480) -> bytes:
    chunk = (b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00"
             + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little"))
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def multipart(items, boundary="TESTBND"):
    """手工拼 multipart/form-data，避免依赖 python-multipart。"""
    out = b""
    for name, data in items:
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
                f'filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        out += data + b"\r\n"
    return out + f"--{boundary}--\r\n".encode(), "multipart/form-data; boundary=" + boundary


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "images.db")
    monkeypatch.setattr(images, "UPLOAD_DIR", Path(tempfile.mkdtemp()) / "uploads")
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def admin_headers(client):
    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    assert r.json()["is_admin"] is True
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def upload(client, headers, listing_id, items):
    body, ct = multipart(items)
    return client.post(
        f"/api/admin/listings/{listing_id}/images",
        content=body, headers={**headers, "Content-Type": ct},
    )


# ---------------------------------------------------------------- 纯标准库图片解析

def test_inspect_supported_formats():
    assert images.inspect_image(make_png(320, 240)) == images.ImageInfo(
        "png", ".png", 320, 240, len(make_png(320, 240)))
    info = images.inspect_image(make_jpeg(200, 100))
    assert (info.kind, info.width, info.height) == ("jpeg", 200, 100)
    info = images.inspect_image(make_webp())
    assert (info.kind, info.width, info.height) == ("webp", 640, 480)


def test_inspect_rejects_non_images_and_malformed():
    bad = [
        b"", b"hello world", b"<svg onload='alert(1)'></svg>",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 10,   # PNG 魔数但结构损坏
        b"\xff\xd8\xff\xe0\x00\x05abc",          # JPEG 无 SOF
        b"RIFF\x00\x00\x00\x00WEBP",             # WebP 无 chunk
        b"\x00" * (images.MAX_FILE_BYTES + 1),  # 超限
    ]
    for data in bad:
        with pytest.raises(images.ImageValidationError):
            images.inspect_image(data)


def test_filename_is_server_generated_and_path_safe():
    info = images.inspect_image(make_png())
    fn = images.new_filename(info)
    assert fn.endswith(".png") and len(fn.split(".")[0]) == 32
    assert images.safe_existing_filename(fn) == fn
    for evil in ["../etc/passwd", "a/b.png", ".hidden", "x.png;rm", "", "a.exe"]:
        assert images.safe_existing_filename(evil) == ""


def test_multipart_parser_handles_multiple_files_and_fields():
    png, jpg = make_png(), make_jpeg()
    body, ct = multipart([("a.png", png), ("b.jpg", jpg)])
    body = body.replace(b"--TESTBND--", b'--TESTBND\r\nContent-Disposition: form-data; name="note"\r\n\r\nhi\r\n--TESTBND--')
    files = images.parse_multipart_files(body, ct)
    assert [(n, d) for n, d in files] == [("a.png", png), ("b.jpg", jpg)]
    with pytest.raises(images.ImageValidationError):
        images.parse_multipart_files(body, "application/json")


# ---------------------------------------------------------------- 权限

def test_admin_account_auto_created_from_env(client):
    h = admin_headers(client)
    me = client.get("/api/me", headers=h).json()
    assert me["is_admin"] is True
    assert database.is_admin_user(me["user_id"])


def test_admin_requires_login_and_role(client):
    assert client.get("/api/admin/listings").status_code == 401
    token = client.post("/api/register", json={"username": "normal", "password": "password123"}).json()
    h = {"Authorization": "Bearer " + token["access_token"]}
    assert token["is_admin"] is False
    for method, path in [
        ("get", "/api/admin/listings"),
        ("get", "/api/admin/listings/1/images"),
        ("post", "/api/admin/listings/1/images"),
        ("delete", "/api/admin/images/1"),
        ("put", "/api/admin/listings/1/images/order"),
    ]:
        resp = getattr(client, method)(path, headers=h)
        assert resp.status_code == 403, (method, path, resp.status_code)


# ---------------------------------------------------------------- 上传

def test_upload_creates_records_and_serves_file(client):
    h = admin_headers(client)
    png = make_png(320, 240)
    r = upload(client, h, 1, [("view.png", png)])
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["total"] == 1 and len(data["created"]) == 1 and data["errors"] == []
    rec = data["created"][0]
    assert rec["is_cover"] is True and rec["sort_order"] == 1
    assert (rec["width"], rec["height"], rec["size_bytes"]) == (320, 240, len(png))
    assert rec["filename"].endswith(".png") and "view.png" not in rec["filename"]
    assert rec["url"] == "/uploads/" + rec["filename"]

    fetched = client.get(rec["url"])
    assert fetched.status_code == 200 and fetched.content == png
    assert fetched.headers["x-content-type-options"] == "nosniff"


def test_upload_multiple_with_partial_errors(client):
    h = admin_headers(client)
    png, jpg = make_png(), make_jpeg()
    r = upload(client, h, 2, [("ok.png", png), ("fake.jpg", b"not an image"), ("ok2.jpg", jpg)])
    assert r.status_code == 201, r.text
    data = r.json()
    assert len(data["created"]) == 2 and len(data["errors"]) == 1
    assert data["errors"][0]["file"] == "fake.jpg"
    items = client.get("/api/listings/2/images").json()["items"]
    assert [x["is_cover"] for x in items] == [True, False]
    assert [x["sort_order"] for x in items] == [1, 2]
    # 被拒文件没有落盘
    assert len(list(images.UPLOAD_DIR.iterdir())) == 2


def test_upload_rejects_svg_and_disguised_text(client):
    h = admin_headers(client)
    r = upload(client, h, 3, [("evil.svg", b"<svg onload='alert(1)'></svg>"),
                              ("evil.png", b"just text")])
    assert r.status_code == 422
    assert client.get("/api/listings/3/images").json()["items"] == []
    assert not images.UPLOAD_DIR.exists() or not any(images.UPLOAD_DIR.iterdir())


def test_upload_limits_and_unknown_listing(client):
    h = admin_headers(client)
    png = make_png()
    assert upload(client, h, 9999, [("a.png", png)]).status_code == 404
    assert upload(client, h, 4, [("a.png", png)] * 11).status_code == 422
    assert upload(client, h, 4, []).status_code == 422
    # 单房源 12 张上限
    upload(client, h, 4, [(f"{i}.png", png) for i in range(10)])
    assert upload(client, h, 4, [(f"x{i}.png", png) for i in range(3)]).status_code == 413
    assert len(client.get("/api/listings/4/images").json()["items"]) == 10
    assert upload(client, h, 4, [("last.png", png)]).status_code == 201
    assert len(client.get("/api/listings/4/images").json()["items"]) == 11


def test_upload_rejects_non_multipart(client):
    h = admin_headers(client)
    r = client.post("/api/admin/listings/5/images", content=b"raw",
                    headers={**h, "Content-Type": "application/octet-stream"})
    assert r.status_code == 422


# ---------------------------------------------------------------- 封面/排序/删除

def test_set_cover_is_unique(client):
    h = admin_headers(client)
    png = make_png()
    data = upload(client, h, 6, [("a.png", png), ("b.png", png)]).json()
    ids = [x["id"] for x in data["created"]]
    r = client.patch(f"/api/admin/images/{ids[1]}", json={"is_cover": True}, headers=h)
    assert r.status_code == 200 and r.json()["item"]["is_cover"] is True
    items = client.get("/api/listings/6/images").json()["items"]
    assert [x["is_cover"] for x in items] == [False, True]
    assert client.patch("/api/admin/images/99999", json={"is_cover": True}, headers=h).status_code == 404


def test_reorder_validates_full_id_set(client):
    h = admin_headers(client)
    png = make_png()
    ids = [x["id"] for x in upload(client, h, 7, [("a.png", png), ("b.png", png), ("c.png", png)]).json()["created"]]
    order = [ids[2], ids[0], ids[1]]
    assert client.put("/api/admin/listings/7/images/order", json={"ids": order}, headers=h).status_code == 200
    assert [x["id"] for x in client.get("/api/listings/7/images").json()["items"]] == order
    for bad in [[ids[0]], order + [99999], order + [order[0]], []]:
        assert client.put("/api/admin/listings/7/images/order", json={"ids": bad}, headers=h).status_code == 422


def test_delete_removes_file_and_promotes_next_cover(client):
    h = admin_headers(client)
    png = make_png()
    created = upload(client, h, 8, [("a.png", png), ("b.png", png)]).json()["created"]
    cover = created[0]
    assert (images.UPLOAD_DIR / cover["filename"]).exists()
    r = client.delete(f"/api/admin/images/{cover['id']}", headers=h)
    assert r.status_code == 200 and r.json()["deleted_filename"] == cover["filename"]
    assert not (images.UPLOAD_DIR / cover["filename"]).exists()
    items = client.get("/api/listings/8/images").json()["items"]
    assert len(items) == 1 and items[0]["is_cover"] is True and items[0]["id"] == created[1]["id"]
    assert client.delete(f"/api/admin/images/{cover['id']}", headers=h).status_code == 404


# ---------------------------------------------------------------- 前台读取

def test_public_endpoints_expose_cover_and_gallery(client):
    h = admin_headers(client)
    png = make_png()
    upload(client, h, 9, [("a.png", png), ("b.png", png)])
    gallery = client.get("/api/listings/9/images").json()
    assert gallery["listing_id"] == 9 and len(gallery["items"]) == 2
    detail = client.get("/api/listings/9").json()
    assert detail["cover_url"] == gallery["items"][0]["url"]
    assert [x["url"] for x in detail["images"]] == [x["url"] for x in gallery["items"]]
    listings = client.get("/api/listings").json()
    assert next(x for x in listings if x["id"] == 9)["cover_url"] == detail["cover_url"]
    assert next(x for x in listings if x["id"] == 10)["cover_url"] == ""
    assert client.get("/api/listings/9999/images").status_code == 404
