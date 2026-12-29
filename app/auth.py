"""认证与身份解析：密码哈希、JWT、游客凭证、统一身份。

安全要点：
- 密码永不落明文，用 pbkdf2_hmac + 随机盐，恒定时间比较；
- 用户 token 与游客凭证都用 HS256 签名，密钥优先取环境变量 JWT_SECRET；
- 身份只来源于服务端签发的凭证（JWT / 签名 Cookie），请求体 client_id
  仅作向后兼容的游客标识，且禁止自报 u_ 前缀冒充登录用户；
- 校验 token 时额外确认用户仍存在，避免已删除用户继续访问。
"""

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass

import jwt

# 开发默认值：本地可离线运行；生产必须通过环境变量覆盖
DEV_SECRET = "homestay-dev-only-secret-change-me-before-production-2026"
SECRET = os.getenv("JWT_SECRET", DEV_SECRET)
ALGORITHM = "HS256"
TOKEN_TTL_SECONDS = 7 * 24 * 3600
VISITOR_TTL_SECONDS = 30 * 24 * 3600
VISITOR_COOKIE = "homestay_visitor"
VISITOR_PREFIX = "v_"
USER_PREFIX = "u_"
PBKDF2_ROUNDS = 200_000


@dataclass(frozen=True)
class Identity:
    """统一身份：client_id 是数据隔离键，user_id 仅登录用户有值。

    source 取值 jwt / visitor / legacy，便于审计与测试断言身份来源。
    """

    client_id: str
    user_id: int | None = None
    authenticated: bool = False
    source: str = "legacy"


def using_dev_secret() -> bool:
    """是否正在使用开发密钥（用于启动告警，不泄露密钥本身）。"""
    return SECRET == DEV_SECRET


def hash_password(password: str) -> str:
    """返回 'salt_hex:hash_hex'，盐随机，避免彩虹表。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"{salt.hex()}:{dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """恒定时间比较，避免时序泄露。"""
    try:
        salt_hex, hash_hex = stored.split(":", 1)
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ROUNDS
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def issue_token(user_id: int) -> str:
    """签发 JWT，载荷含 uid / iat / exp。"""
    now = int(time.time())
    payload = {"uid": user_id, "iat": now, "exp": now + TOKEN_TTL_SECONDS}
    return jwt.encode(payload, SECRET, algorithm=ALGORITHM)


def decode_token(token: str) -> int:
    """校验签名与有效期，返回 user_id；任何异常都视为无效凭证。"""
    payload = jwt.decode(token, SECRET, algorithms=[ALGORITHM])
    uid = payload.get("uid")
    if not isinstance(uid, int) or uid <= 0:
        raise jwt.InvalidTokenError("无效的用户标识")
    return uid


def token_expires_at(token: str) -> int:
    """校验签名与有效期，返回 exp 时间戳（秒）；无效 token 抛异常。"""
    payload = jwt.decode(token, SECRET, algorithms=[ALGORITHM])
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        raise jwt.InvalidTokenError("缺少有效期")
    return int(exp)


def refresh_threshold_seconds() -> int:
    """前端滑动续期阈值：剩余有效期低于该值时主动换新 token。"""
    return 24 * 3600


def client_id_for_user(user_id: int) -> str:
    """把登录用户映射为 feedback 表使用的隔离键。"""
    return f"u_{user_id}"


def require_secure_secret() -> None:
    """生产环境禁止使用开发密钥，防止 token 被任意伪造。

    仅当 APP_ENV=production 时强制；本地开发保留离线可用。
    """
    if os.getenv("APP_ENV", "").lower() == "production" and using_dev_secret():
        raise RuntimeError("生产环境必须设置 JWT_SECRET，禁止使用开发默认密钥")


def new_visitor_id() -> str:
    """服务端生成一个不可猜测的游客标识。"""
    return f"{VISITOR_PREFIX}{secrets.token_hex(16)}"


def issue_visitor_token(visitor_id: str) -> str:
    """签发游客凭证（JWT，含 scope 区分于登录 token）。"""
    now = int(time.time())
    payload = {
        "vid": visitor_id,
        "scope": "visitor",
        "iat": now,
        "exp": now + VISITOR_TTL_SECONDS,
    }
    return jwt.encode(payload, SECRET, algorithm=ALGORITHM)


def decode_visitor_token(token: str) -> str:
    """校验游客凭证签名与 scope，返回 visitor_id。"""
    payload = jwt.decode(token, SECRET, algorithms=[ALGORITHM])
    if payload.get("scope") != "visitor":
        raise jwt.InvalidTokenError("凭证 scope 错误")
    vid = payload.get("vid")
    if not isinstance(vid, str) or not vid.startswith(VISITOR_PREFIX):
        raise jwt.InvalidTokenError("无效的游客标识")
    return vid


def parse_identity(
    authorization: str,
    visitor_token: str,
    body_client_id: str,
    user_exists,
) -> Identity:
    """统一身份解析：JWT > 签名游客凭证 > legacy client_id。

    安全闸门：
    1. 携带 Authorization 时格式/签名错误一律 401，不静默降级；
    2. 游客凭证由服务端签名，客户端无法伪造他人的 v_ 身份；
    3. 无凭证时降级到 legacy client_id，但禁止自报 u_ 前缀冒充登录用户，
       也不接受伪造的 v_ 前缀（这类身份只能来自签名 Cookie）。
    """
    header = authorization.strip()
    if header:
        if not header.startswith("Bearer "):
            raise ValueError("认证格式错误")
        try:
            uid = decode_token(header[len("Bearer "):].strip())
        except Exception:
            raise ValueError("凭证无效或已过期")
        if not user_exists(uid):
            raise ValueError("用户不存在")
        return Identity(client_id_for_user(uid), uid, True, "jwt")

    if visitor_token:
        try:
            vid = decode_visitor_token(visitor_token)
            return Identity(vid, None, False, "visitor")
        except Exception:
            # 伪造/过期的游客凭证不静默降级到 body，否则仍可串号；
            # 视为无凭证，交由调用方决定是否 401。
            raise ValueError("游客凭证无效")

    cid = (body_client_id or "").strip() or "anonymous"
    if cid.startswith(USER_PREFIX) or cid.startswith(VISITOR_PREFIX):
        # 关键闸门：u_（登录用户）与 v_（签名游客）只能由服务端凭证产生
        raise ValueError("身份标识须通过登录或游客凭证获取")
    return Identity(cid, None, False, "legacy")
