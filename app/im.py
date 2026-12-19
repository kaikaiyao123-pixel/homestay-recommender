"""即时通讯：一次性握手票据 + WebSocket 实时通道 + 会话/消息 HTTP 接口。

设计要点：
- 浏览器 WebSocket API 不能带自定义头，故不把长期 JWT 塞进 URL：
  先 POST /api/im/ticket（带 Authorization）换 60 秒一次性 ticket，握手即销毁。
- Origin 校验手工比对 CORS 白名单（CORS 中间件对 WS 不生效），防跨站劫持。
- 每条消息先落库（client_msg_id 唯一键幂等）→ 回 ack → 广播，断线可用
  after_id 增量补齐；在线状态/输入中/已读回执只在内存维护，不落库。
- 与 AI 智能客服（chat_sessions / chat_messages / /api/chat）完全隔离。
"""

import asyncio
import json
import os
import time
import uuid
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app import auth, database as db

router = APIRouter(prefix="/api")

AGENT_CHANNEL = "@agents"          # 所有客服连接订阅的广播频道（工作台列表实时刷新）
MAX_MISSED_HEARTBEATS = 3          # 连续 3 次心跳无响应后剔除连接


# ---------------------------------------------------------------- 连接管理器

class ConnectionManager:
    """连接表：本地内存 + 可选 Redis 跨实例广播（B2）。

    未配置 IM_REDIS_URL 时行为与单进程完全一致（测试零回归）；
    配置后用 Redis pub/sub 把帧广播到其它 IM 实例，实现多实例横向扩展。
    """

    REDIS_CHANNEL = "homestay:im:broadcast"

    def __init__(self):
        self.channels: dict[str, set[WebSocket]] = {}
        self.meta: dict[WebSocket, dict] = {}
        self._instance_id = uuid.uuid4().hex
        self._redis = None
        self._redis_task: asyncio.Task | None = None

    def _redis_url(self) -> str:
        return os.getenv("IM_REDIS_URL", "").strip()

    def _get_redis(self):
        """惰性创建 redis 客户端；无配置或 redis 未安装时返回 None。"""
        if not self._redis_url():
            return None
        if self._redis is None:
            try:
                import redis
                self._redis = redis.Redis.from_url(self._redis_url())
            except Exception:
                return None
        return self._redis

    async def _ensure_listener(self) -> None:
        """首次跨实例广播时启动订阅后台任务（只启动一次）。"""
        if self._redis_task is not None:
            return
        client = self._get_redis()
        if client is None:
            return
        try:
            self._redis_task = asyncio.create_task(self._listen_redis())
        except RuntimeError:
            pass  # 无运行中的事件循环（同步测试），跳过

    async def _listen_redis(self) -> None:
        """订阅广播频道，收到其它实例的帧后投递给本进程连接。"""
        client = self._get_redis()
        if client is None:
            return
        try:
            pubsub = client.pubsub()
            pubsub.subscribe(self.REDIS_CHANNEL)
            loop = asyncio.get_running_loop()
            while True:
                message = await loop.run_in_executor(None, pubsub.get_message, True, 1.0)
                if not message or message.get("type") != "message":
                    await asyncio.sleep(0.01)
                    continue
                try:
                    envelope = json.loads(message["data"])
                except Exception:
                    continue
                if envelope.get("instance") == self._instance_id:
                    continue  # 忽略自己发布的，避免重复
                await self._deliver_local(envelope["conversation_id"], envelope["frame"])
        except asyncio.CancelledError:
            return
        except Exception:
            return  # Redis 故障不影响本进程本地广播

    async def _deliver_local(self, conversation_id: str, frame: dict, exclude: WebSocket | None = None) -> None:
        """投递给本进程内该会话与客服工作台的连接。"""
        targets = set(self.channels.get(conversation_id, ())) | set(self.channels.get(AGENT_CHANNEL, ()))
        if exclude is not None:
            targets.discard(exclude)
        for ws in list(targets):
            await self.send(ws, frame)

    def connect(self, ws: WebSocket, channel: str, identity: dict) -> None:
        self.channels.setdefault(channel, set()).add(ws)
        info = self.meta.setdefault(ws, {
            "identity": identity,
            "channels": set(),
            "rate": deque(),
            "missed": 0,
        })
        info["channels"].add(channel)

    def attach(self, ws: WebSocket, channel: str) -> None:
        """客服切换到某会话时追加订阅。"""
        self.channels.setdefault(channel, set()).add(ws)
        if ws in self.meta:
            self.meta[ws]["channels"].add(channel)

    def disconnect(self, ws: WebSocket) -> None:
        info = self.meta.pop(ws, None)
        if info:
            for channel in info["channels"]:
                peers = self.channels.get(channel)
                if peers:
                    peers.discard(ws)
                    if not peers:
                        self.channels.pop(channel, None)

    def online_count(self, channel: str) -> int:
        return len(self.channels.get(channel, ()))

    async def send(self, ws: WebSocket, frame: dict) -> bool:
        try:
            await ws.send_text(json.dumps(frame, ensure_ascii=False))
            return True
        except Exception:
            self.disconnect(ws)
            return False

    async def broadcast(self, conversation_id: str, frame: dict, exclude: WebSocket | None = None) -> None:
        """发给该会话的所有连接 + 客服工作台频道（同一 ws 只发一次）。

        本地投递 +（可选）Redis 发布到其它实例。exclude 仅作用于本进程，
        因为排除通常是为了不回发给触发者（其连接只在本进程）。
        """
        await self._deliver_local(conversation_id, frame, exclude=exclude)
        if not self._redis_url():
            return
        await self._ensure_listener()
        client = self._get_redis()
        if client is None:
            return
        envelope = json.dumps({
            "instance": self._instance_id,
            "conversation_id": conversation_id,
            "frame": frame,
        }, ensure_ascii=False)
        try:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, client.publish, self.REDIS_CHANNEL, envelope)
        except Exception:
            pass  # Redis 故障不影响本地广播

    async def presence(self, conversation_id: str) -> None:
        await self.broadcast(conversation_id, {
            "type": "presence",
            "conversation_id": conversation_id,
            "online_count": self.online_count(conversation_id),
            "agent_online": self.online_count(AGENT_CHANNEL) > 0,
        })


manager = ConnectionManager()


# ---------------------------------------------------------------- 身份与权限

def _identity(request: Request) -> auth.Identity:
    try:
        return auth.parse_identity(
            authorization=request.headers.get("Authorization", ""),
            visitor_token=request.cookies.get(auth.VISITOR_COOKIE, ""),
            body_client_id="",
            user_exists=db.user_exists,
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


def _identity_info(request: Request) -> dict:
    """登录用户的完整身份信息（含角色）；未登录一律 401。"""
    identity = _identity(request)
    if not identity.authenticated or identity.user_id is None:
        raise HTTPException(status_code=401, detail="请先登录")
    role, active = db.get_user_role(identity.user_id)
    if not active:
        raise HTTPException(status_code=401, detail="账号已停用")
    return {
        "client_id": identity.client_id,
        "user_id": identity.user_id,
        "username": db.get_username(identity.user_id),
        "role": role,
        "is_agent": db.ROLE_LEVEL.get(role, 0) >= db.ROLE_LEVEL["viewer"],
    }


def _role(min_role: str):
    def dependency(request: Request) -> dict:
        info = _identity_info(request)
        if db.ROLE_LEVEL.get(info["role"], 0) < db.ROLE_LEVEL[min_role]:
            raise HTTPException(status_code=403, detail="需要 %s 及以上权限" % min_role)
        return info
    return dependency


_require_login = Depends(_identity_info)
_require_viewer = Depends(_role("viewer"))
_require_operator = Depends(_role("operator"))


def _allowed_origin(origin: str) -> bool:
    """CORS 中间件不覆盖 WebSocket，握手时手工比对 Origin 防 CSWSH。"""
    allowed = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
    if not allowed or "*" in allowed or not origin:
        return True  # 本地开发 / 非浏览器客户端
    return origin.rstrip("/") in [o.rstrip("/") for o in allowed]


def _audit(request: Request, info: dict, action: str, target_id: str,
           before=None, after=None) -> None:
    try:
        db.write_audit_log(
            int(info["user_id"]), info["username"], action, "im_conversation", target_id,
            json.dumps(before or {}, ensure_ascii=False),
            json.dumps(after or {}, ensure_ascii=False),
            request.client.host if request.client else "",
        )
    except Exception:
        pass


def _owns(info: dict, conversation: dict) -> bool:
    return info["is_agent"] or conversation["client_id"] == info["client_id"]


def _conversation_or_404(conv_id: str) -> dict:
    conv = db.im_get_conversation(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return conv


# ---------------------------------------------------------------- HTTP：握手票据


@router.post("/im/ticket")
def post_ticket(request: Request, info: dict = _require_login):
    """用 JWT 换 60 秒一次性 WS 票据；票据绑定身份与允许加入的会话。"""
    payload = dict(info)
    # 原生客户端无浏览器 Origin，用请求头标记来源以便审计区分（web 为默认）。
    client_type = str(request.headers.get("X-Client-Type", "web")).strip().lower()
    payload["client_type"] = client_type if client_type in ("web", "android", "ios") else "web"
    if info["is_agent"]:
        payload["conversation_id"] = ""
    else:
        conv = db.im_get_or_create_conversation(info["client_id"], info["user_id"])
        payload["conversation_id"] = conv["id"]
    ticket, expires = db.im_issue_ticket(json.dumps(payload, ensure_ascii=False))
    return {
        "ticket": ticket,
        "expires_at": expires,
        "identity": payload,
        "conversation": db.im_get_conversation(payload["conversation_id"]) if payload["conversation_id"] else None,
    }


# ---------------------------------------------------------------- HTTP：用户侧会话


class ConversationRequest(BaseModel):
    content: str = Field(default="", max_length=db.IM_MAX_CONTENT)


class ReadRequest(BaseModel):
    last_id: int = Field(default=0, ge=0)


class MessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=db.IM_MAX_CONTENT)
    client_msg_id: str = Field(default="", max_length=80)


@router.post("/im/conversations")
async def post_conversation(payload: ConversationRequest | None = None, info: dict = _require_login):
    """固定会话：复用当前用户唯一会话；可带首条消息。"""
    conv = db.im_get_or_create_conversation(info["client_id"], info["user_id"])
    if payload and payload.content.strip() and not db.im_list_messages(conv["id"], 0, 1):
        text = payload.content.strip()
        msg, created = db.im_append_message(
            conv["id"], "user", info["client_id"], text, "open-" + __import__("uuid").uuid4().hex
        )
        if created:
            await manager.broadcast(conv["id"], {"type": "message", "message": msg})
    return db.im_get_conversation(conv["id"])


@router.get("/im/conversations")
def get_conversations(info: dict = _require_login):
    conv = db.im_get_conversation_by_client(info["client_id"])
    return {"items": [conv] if conv else [], "count": 1 if conv else 0}


@router.get("/im/conversations/{conv_id}/messages")
def get_messages(conv_id: str, after_id: int = 0, limit: int = 50,
                 info: dict = _require_login):
    conv = _conversation_or_404(conv_id)
    if not _owns(info, conv):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"items": db.im_list_messages(conv_id, after_id, limit), "conversation_id": conv_id}


@router.post("/im/conversations/{conv_id}/message")
async def user_reply(conv_id: str, payload: MessageRequest, info: dict = _require_login):
    """HTTP 发送兜底：WS 断开时用户仍可发送，重连后 after_id 补齐不重复。"""
    conv = _conversation_or_404(conv_id)
    if conv["client_id"] != info["client_id"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    msg, created = _store_message(
        conv_id, "user", info["client_id"], payload.content, payload.client_msg_id
    )
    if created:
        await manager.broadcast(conv_id, {"type": "message", "message": msg})
    return {"message": msg, "created": created}


@router.post("/im/conversations/{conv_id}/read")
async def post_read(conv_id: str, payload: ReadRequest | None = None, info: dict = _require_login):
    conv = _conversation_or_404(conv_id)
    if not _owns(info, conv):
        raise HTTPException(status_code=404, detail="会话不存在")
    last_id = payload.last_id if payload else 0
    updated = db.im_mark_read(conv_id, "agent" if info["is_agent"] else "user", last_id)
    await manager.broadcast(conv_id, {
        "type": "read", "conversation_id": conv_id,
        "reader": "agent" if info["is_agent"] else "user", "last_id": last_id,
    })
    return updated


# ---------------------------------------------------------------- HTTP：运营工作台


@router.get("/admin/im/conversations")
def admin_conversations(status: str = "", unread_only: bool = False,
                        info: dict = _require_viewer):
    if status and status not in db.IM_CONVERSATION_STATUSES:
        raise HTTPException(status_code=422, detail="无效的会话状态")
    items = db.im_admin_list_conversations(status=status, unread_only=unread_only)
    return {"items": items, "count": len(items), "agent_online": manager.online_count(AGENT_CHANNEL)}


@router.get("/admin/im/conversations/{conv_id}/messages")
def admin_messages(conv_id: str, after_id: int = 0, limit: int = 100,
                   info: dict = _require_viewer):
    _conversation_or_404(conv_id)
    return {"items": db.im_list_messages(conv_id, after_id, limit), "conversation_id": conv_id}


@router.post("/admin/im/conversations/{conv_id}/assign")
async def admin_assign(conv_id: str, request: Request, info: dict = _require_operator):
    before = _conversation_or_404(conv_id)
    after = db.im_update_conversation(conv_id, status="open", assigned_to=info["user_id"])
    _audit(request, info, "im_assign", conv_id, before, after)
    await manager.broadcast(conv_id, {"type": "conversation", "conversation": after})
    return after


@router.post("/admin/im/conversations/{conv_id}/close")
async def admin_close(conv_id: str, request: Request, info: dict = _require_operator):
    before = _conversation_or_404(conv_id)
    after = db.im_update_conversation(conv_id, status="closed")
    _audit(request, info, "im_close", conv_id, before, after)
    await manager.broadcast(conv_id, {"type": "conversation", "conversation": after})
    return after


@router.post("/admin/im/conversations/{conv_id}/message")
async def admin_reply(conv_id: str, payload: MessageRequest, info: dict = _require_operator):
    """HTTP 回复兜底：WS 不可用时工作台仍可回复，走同一幂等落库与广播。"""
    _conversation_or_404(conv_id)
    msg, created = _store_message(
        conv_id, "agent", str(info["user_id"]), payload.content, payload.client_msg_id
    )
    if created:
        await manager.broadcast(conv_id, {"type": "message", "message": msg})
    return {"message": msg, "created": created}


# ---------------------------------------------------------------- 消息落库与广播


def _store_message(conv_id: str, sender_type: str, sender_id: str,
                   content: str, client_msg_id: str) -> tuple[dict, bool]:
    text = (content or "").strip()
    if not text:
        raise ValueError("EMPTY_CONTENT")
    if len(text) > db.IM_MAX_CONTENT:
        raise ValueError("TOO_LONG")
    msg, created = db.im_append_message(conv_id, sender_type, sender_id, text, client_msg_id or "")
    if msg is None:
        raise LookupError("NOT_FOUND")
    return msg, created


async def _frame_error(ws: WebSocket, code: str, message: str) -> None:
    await manager.send(ws, {"type": "error", "code": code, "message": message})


def _check_rate(info: dict) -> bool:
    now = time.monotonic()
    q = info["rate"]
    while q and now - q[0] > 10:
        q.popleft()
    if len(q) >= db.IM_RATE_LIMIT:
        return False
    q.append(now)
    return True


async def _handle_frame(ws: WebSocket, identity: dict, raw: str) -> None:
    """处理客户端帧；协议见模块文档。"""
    try:
        frame = json.loads(raw)
    except Exception:
        await _frame_error(ws, "BAD_FRAME", "帧格式错误")
        return
    if not isinstance(frame, dict):
        await _frame_error(ws, "BAD_FRAME", "帧格式错误")
        return
    kind = frame.get("type")
    if kind == "ping":
        await manager.send(ws, {"type": "pong"})
        return

    conv_id = str(frame.get("conversation_id") or "")
    if identity["is_agent"] and kind == "subscribe":
        conv = db.im_get_conversation(conv_id)
        if conv is None:
            await _frame_error(ws, "NOT_FOUND", "会话不存在")
            return
        manager.attach(ws, conv_id)
        await manager.send(ws, {"type": "subscribed", "conversation_id": conv_id,
                               "messages": db.im_list_messages(conv_id, 0, 100)})
        await manager.presence(conv_id)
        return

    if not identity["is_agent"]:
        conv_id = identity["conversation_id"]
    conv = db.im_get_conversation(conv_id) if conv_id else None
    if conv is None:
        await _frame_error(ws, "NOT_FOUND", "会话不存在")
        return
    if not _owns(identity, conv):
        await _frame_error(ws, "FORBIDDEN", "无权访问该会话")
        return

    if kind == "send":
        if identity["is_agent"] and db.ROLE_LEVEL.get(identity["role"], 0) < db.ROLE_LEVEL["operator"]:
            await _frame_error(ws, "FORBIDDEN", "只读角色不可回复")
            return
        text = str(frame.get("content") or "").strip()
        if not text or len(text) > db.IM_MAX_CONTENT:
            await _frame_error(ws, "EMPTY_CONTENT" if not text else "TOO_LONG", "消息内容不合法")
            return
        # 内容校验通过后才计入限流配额，避免无效输入消耗发送额度
        if not _check_rate(manager.meta[ws]):
            await _frame_error(ws, "RATE_LIMIT", "发送过于频繁")
            return
        client_msg_id = str(frame.get("client_msg_id") or "")[:80]
        msg, created = _store_message(
            conv_id,
            "agent" if identity["is_agent"] else "user",
            str(identity["user_id"]) if identity["is_agent"] else identity["client_id"],
            text, client_msg_id,
        )
        await manager.send(ws, {"type": "ack", "client_msg_id": client_msg_id,
                                "id": msg["id"], "created_at": msg["created_at"],
                                "duplicate": not created})
        if created:
            await manager.broadcast(conv_id, {"type": "message", "message": msg})
        await manager.broadcast(conv_id, {
            "type": "conversation", "conversation": db.im_get_conversation(conv_id)
        })
        return

    if kind == "typing":
        await manager.broadcast(conv_id, {
            "type": "typing", "conversation_id": conv_id,
            "from": "agent" if identity["is_agent"] else "user",
        }, exclude=ws)
        return

    if kind == "read":
        last_id = int(frame.get("last_id") or 0)
        db.im_mark_read(conv_id, "agent" if identity["is_agent"] else "user", last_id)
        await manager.broadcast(conv_id, {
            "type": "read", "conversation_id": conv_id,
            "reader": "agent" if identity["is_agent"] else "user", "last_id": last_id,
        })
        return

    await _frame_error(ws, "BAD_FRAME", "未知帧类型")


# ---------------------------------------------------------------- WebSocket 通道


@router.websocket("/im/ws")
async def im_websocket(websocket: WebSocket, ticket: str = "", conversation_id: str = ""):
    """实时通道：ticket 一次性消费 + Origin 白名单 + 心跳 + 帧循环。"""
    origin = websocket.headers.get("origin", "")
    if not _allowed_origin(origin):
        await websocket.close(code=4403)
        return
    raw = db.im_consume_ticket(ticket)
    if raw is None:
        await websocket.close(code=4401)
        return
    try:
        identity = json.loads(raw)
    except Exception:
        await websocket.close(code=4401)
        return
    # 票据签发后账号可能被停用，握手时再校验一次
    uid = int(identity.get("user_id") or 0)
    _, active = db.get_user_role(uid)
    if not active:
        await websocket.close(code=4401)
        return

    channel = AGENT_CHANNEL if identity["is_agent"] else identity["conversation_id"]
    await websocket.accept()
    manager.connect(websocket, channel, identity)
    if identity["is_agent"] and conversation_id and db.im_get_conversation(conversation_id):
        manager.attach(websocket, conversation_id)
    try:
        await manager.send(websocket, {
            "type": "hello", "identity": identity,
            "conversation": db.im_get_conversation(conversation_id or identity["conversation_id"])
            if (conversation_id or identity["conversation_id"]) else None,
        })
        if not identity["is_agent"]:
            await manager.presence(identity["conversation_id"])
        while True:
            try:
                text = await asyncio.wait_for(
                    websocket.receive_text(), timeout=db.IM_HEARTBEAT_SECONDS
                )
            except asyncio.TimeoutError:
                info = manager.meta.get(websocket)
                if info is None:
                    break
                info["missed"] += 1
                if info["missed"] >= MAX_MISSED_HEARTBEATS:
                    await websocket.close(code=4401)
                    break
                if not await manager.send(websocket, {"type": "ping"}):
                    break
                continue
            info = manager.meta.get(websocket)
            if info is not None:
                info["missed"] = 0
            await _handle_frame(websocket, identity, text)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        manager.disconnect(websocket)
        if not identity["is_agent"]:
            await manager.presence(identity["conversation_id"])
