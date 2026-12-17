"""房源图片：纯标准库的文件校验与存储工具（不引入 Pillow 等新依赖）。

安全要点：
- 只认 JPEG / PNG / WebP 三种魔数，不信任扩展名与 Content-Type；
- 用文件头解析真实尺寸（JPEG SOF、PNG IHDR、WebP VP8/VP8L/VP8X），
  拒绝畸形结构，避免把文本/脚本伪装成图片；
- 文件名由服务端 uuid4 生成，原文件名不落盘，杜绝路径穿越；
- 原样存储（剥离不了的 EXIF 由浏览器不作为脚本执行，配合 nosniff 响应头）。
"""

from __future__ import annotations

import os
import re
import struct
import uuid
from dataclasses import dataclass
from pathlib import Path

# 上传规格（与方案一致）
MAX_FILE_BYTES = 5 * 1024 * 1024       # 单文件 ≤ 5MB
MAX_IMAGES_PER_LISTING = 12            # 单房源 ≤ 12 张
MAX_FILES_PER_REQUEST = 10             # 单次请求 ≤ 10 张
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(Path(__file__).parent.parent / "uploads")))

# 允许的扩展名（由魔数反推，不采纳客户端扩展名）
EXT_BY_KIND = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}


class ImageValidationError(ValueError):
    """图片校验失败，消息可直接返回给调用方。"""


@dataclass(frozen=True)
class ImageInfo:
    kind: str
    ext: str
    width: int
    height: int
    size_bytes: int


def _jpeg_size(data: bytes) -> tuple[int, int]:
    """遍历 JPEG marker 段，从 SOF 读 height/width。"""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ImageValidationError("不是有效的 JPEG 图片")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        pos += 2
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            continue
        if pos + 2 > len(data):
            break
        seg_len = struct.unpack_from(">H", data, pos)[0]
        if seg_len < 2 or pos + seg_len > len(data):
            raise ImageValidationError("JPEG 结构损坏")
        # SOF0/1/2/3/5/6/7/9/10/11/13/14/15 都携带尺寸；排除 DHT/JPG/DAC
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if seg_len < 7:
                raise ImageValidationError("JPEG 尺寸段不完整")
            height, width = struct.unpack_from(">HH", data, pos + 3)
            return width, height
        pos += seg_len
    raise ImageValidationError("JPEG 缺少尺寸信息")


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageValidationError("不是有效的 PNG 图片")
    if data[12:16] != b"IHDR":
        raise ImageValidationError("PNG 缺少 IHDR 块")
    chunk_len = struct.unpack_from(">I", data, 8)[0]
    if chunk_len < 13 or len(data) < 8 + 12 + chunk_len:
        raise ImageValidationError("PNG 结构损坏")
    width, height = struct.unpack_from(">II", data, 16)
    return width, height


def _webp_size(data: bytes) -> tuple[int, int]:
    """解析 WebP 容器：VP8（有损）/ VP8L（无损）/ VP8X（扩展）。"""
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ImageValidationError("不是有效的 WebP 图片")
    pos = 12
    while pos + 8 <= len(data):
        fourcc = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        body = pos + 8
        if body + size > len(data):
            raise ImageValidationError("WebP 结构损坏")
        chunk = data[body:body + size]
        if fourcc == b"VP8 ":
            if len(chunk) < 10 or chunk[3:6] != b"\x9d\x01\x2a":
                raise ImageValidationError("WebP VP8 帧头无效")
            width = struct.unpack_from("<H", chunk, 6)[0] & 0x3FFF
            height = struct.unpack_from("<H", chunk, 8)[0] & 0x3FFF
            return width, height
        if fourcc == b"VP8L":
            if len(chunk) < 5 or chunk[0] != 0x2F:
                raise ImageValidationError("WebP VP8L 帧头无效")
            bits = struct.unpack_from("<I", chunk, 1)[0]
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if fourcc == b"VP8X":
            if len(chunk) < 10:
                raise ImageValidationError("WebP VP8X 帧头无效")
            width = int.from_bytes(chunk[4:7], "little") + 1
            height = int.from_bytes(chunk[7:10], "little") + 1
            return width, height
        pos = body + size + (size & 1)  # RIFF chunk 按偶数字节对齐
    raise ImageValidationError("WebP 缺少可识别的图像数据")


def inspect_image(data: bytes) -> ImageInfo:
    """校验魔数与结构，返回图片类型/扩展名/尺寸；不合格抛 ImageValidationError。"""
    if not data:
        raise ImageValidationError("文件为空")
    if len(data) > MAX_FILE_BYTES:
        raise ImageValidationError("图片超过 5MB 限制")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        kind, width, height = "png", *_png_size(data)
    elif data[:2] == b"\xff\xd8":
        kind, width, height = "jpeg", *_jpeg_size(data)
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind, width, height = "webp", *_webp_size(data)
    else:
        # 明确拒绝 SVG / 其它可执行或未知格式（不信任扩展名与 Content-Type）
        raise ImageValidationError("仅支持 JPG / PNG / WebP 图片")
    if not (1 <= width <= 20000 and 1 <= height <= 20000):
        raise ImageValidationError("图片尺寸不合法")
    return ImageInfo(kind=kind, ext=EXT_BY_KIND[kind], width=width,
                     height=height, size_bytes=len(data))


def new_filename(info: ImageInfo) -> str:
    """服务端生成不可猜测的文件名（不含任何用户输入）。"""
    return uuid.uuid4().hex + info.ext


def safe_existing_filename(filename: str) -> str:
    """校验数据库里读出的文件名，防止路径穿越；非法返回空串。"""
    if not filename or filename != os.path.basename(filename):
        return ""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        return ""
    stem, ext = os.path.splitext(filename)
    if ext.lower() not in EXT_BY_KIND.values() or not stem.isalnum() or len(stem) > 64:
        return ""
    return filename


def ensure_upload_dir() -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOAD_DIR


def write_file(filename: str, data: bytes) -> Path:
    """原子写入上传文件；filename 必须来自 new_filename/safe_existing_filename。"""
    safe = safe_existing_filename(filename)
    if not safe:
        raise ImageValidationError("非法文件名")
    target = ensure_upload_dir() / safe
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return target


def remove_file(filename: str) -> None:
    """删除磁盘文件；不存在视为成功。"""
    safe = safe_existing_filename(filename)
    if not safe:
        return
    try:
        (ensure_upload_dir() / safe).unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------- multipart 解析

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_FILENAME_RE = re.compile(r'filename\*?=(?:UTF-8\'\'|"([^"]*)"|([^;\s]+))', re.IGNORECASE)


def parse_multipart_files(body: bytes, content_type: str) -> list[tuple[str, bytes]]:
    """按 RFC 7578 解析 multipart/form-data，返回 [(原始文件名, 文件字节), ...]。

    纯标准库实现，避免引入 python-multipart；boundary 为浏览器生成的随机串，
    用字节 split 精确保留图片二进制（只剥离分隔符前的 CRLF）。
    """
    m = _BOUNDARY_RE.search(content_type or "")
    if not m or "multipart/form-data" not in (content_type or "").lower():
        raise ImageValidationError("请求需使用 multipart/form-data")
    boundary = (m.group(1) or m.group(2) or "").encode("utf-8")
    if not boundary or len(boundary) > 200:
        raise ImageValidationError("无效的 multipart 边界")
    delim = b"--" + boundary
    out: list[tuple[str, bytes]] = []
    for chunk in body.split(delim):
        if not chunk.startswith(b"\r\n"):
            continue  # 首段空串 / 结束标记 "--"
        chunk = chunk[2:]
        head, sep, data = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        headers = head.decode("utf-8", "replace")
        disposition = next(
            (line for line in headers.split("\r\n") if line.lower().startswith("content-disposition:")),
            "",
        )
        if "form-data" not in disposition.lower():
            continue
        fm = _FILENAME_RE.search(disposition)
        if not fm:
            continue  # 普通文本字段，不是文件
        original = fm.group(1) if fm.group(1) is not None else (fm.group(2) or "")
        original = original.strip('"')
        out.append((original[:200], data))
    return out
