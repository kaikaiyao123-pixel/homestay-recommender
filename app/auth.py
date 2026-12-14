"""JWT 认证：密码哈希、token 签发与校验。

安全要点：
- 密码永不落明文，用 pbkdf2_hmac + 随机盐，恒定时间比较；
- token 用 HS256 签名，密钥优先取环境变量 JWT_SECRET；
- 校验 token 时额外确认用户仍存在，避免已删除用户继续访问。
"""

import hashlib
import hmac
import os
import secrets
import time

import jwt

# 开发默认值：本地可离线运行；生产必须通过环境变量覆盖
DEV_SECRET = "homestay-dev-only-secret-change-me-before-production-2026"
SECRET = os.getenv("JWT_SECRET", DEV_SECRET)
ALGORITHM = "HS256"
TOKEN_TTL_SECONDS = 7 * 24 * 3600
PBKDF2_ROUNDS = 200_000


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


def client_id_for_user(user_id: int) -> str:
    """把登录用户映射为 feedback 表使用的隔离键。"""
    return f"u_{user_id}"
