"""从 FastAPI 应用导出移动端契约：OpenAPI + IM WebSocket 帧协议。

用法：python scripts/export_mobile_contract.py
契约文件提交到 mobile/contract/，CI/自检会校验其与服务端不漂移。
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "mobile" / "contract"


def main() -> None:
    from app.main import app

    OUT.mkdir(parents=True, exist_ok=True)
    spec = app.openapi()
    (OUT / "openapi.json").write_text(
        json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    # WebSocket 帧协议单独描述（OpenAPI 不覆盖 WS）
    frames = {
        "endpoint": "/api/im/ws?ticket=<one-shot>",
        "auth": "POST /api/im/ticket with Authorization: Bearer <jwt> -> ticket(60s)",
        "client_to_server": {
            "send": {"conversation_id": "string", "client_msg_id": "string", "content": "string<=2000"},
            "typing": {"conversation_id": "string"},
            "read": {"conversation_id": "string", "last_id": "int"},
            "subscribe": {"conversation_id": "string"},
            "ping": {},
        },
        "server_to_client": {
            "hello": {"identity": "object", "conversation": "object|null"},
            "message": {"message": "ImMessage"},
            "ack": {"client_msg_id": "string", "id": "int", "created_at": "int", "duplicate": "bool"},
            "typing": {"conversation_id": "string", "from": "user|agent"},
            "read": {"conversation_id": "string", "reader": "user|agent", "last_id": "int"},
            "conversation": {"conversation": "object"},
            "presence": {"agent_online": "bool"},
            "subscribed": {"conversation_id": "string", "messages": "ImMessage[]"},
            "error": {"code": "string", "message": "string"},
            "pong": {},
        },
        "close_codes": {"4401": "凭证失效", "4403": "越权", "4404": "会话不存在", "4429": "限流"},
        "im_message": {
            "id": "int", "conversation_id": "string", "sender_type": "user|agent|system",
            "sender_id": "string", "content": "string", "client_msg_id": "string",
            "created_at": "int(ns)", "read_at": "int(ns)|null",
        },
    }
    (OUT / "im_frames.json").write_text(
        json.dumps(frames, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print("exported:", OUT / "openapi.json", "and im_frames.json")


if __name__ == "__main__":
    main()
