"""大模型客户端：OpenAI-compatible Chat Completions，纯标准库实现。

配置（环境变量，优先级：构造参数 > 环境变量 > 默认值）：
- LLM_API_KEY    密钥。未配置时 OpenAIChatModel.available=False，Agent 自动降级。
- LLM_BASE_URL   兼容端点，默认 https://api.openai.com/v1
- LLM_MODEL      模型名，默认 gpt-4o-mini
- LLM_TIMEOUT    单次请求超时秒数，默认 20

只要填入任意 OpenAI-compatible 服务的 key 与端点（OpenAI / DeepSeek /
通义 / Moonshot / 智谱 / 本地 Ollama 等），本模块就会发出真实的
POST {base_url}/chat/completions 请求，而不是模拟调用。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT = 20.0


class LLMError(RuntimeError):
    """大模型调用失败或输出无法解析。"""


@dataclass
class LLMReply:
    content: str
    model: str


class ChatModel(Protocol):
    """Agent 依赖的模型接口，便于测试时注入 mock。"""

    name: str
    used_llm: bool

    def decide(self, system: str, user: str) -> LLMReply:
        ...


class OpenAIChatModel:
    """通过 urllib 调用 chat/completions，无任何第三方 SDK 依赖。"""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
    ):
        raw_key = api_key if api_key is not None else os.getenv("LLM_API_KEY", "")
        self._api_key = str(raw_key).strip()
        self.base_url = str(
            base_url or os.getenv("LLM_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        self.model = str(model or os.getenv("LLM_MODEL") or DEFAULT_MODEL)
        self.timeout = float(timeout or os.getenv("LLM_TIMEOUT") or DEFAULT_TIMEOUT)

    @property
    def name(self) -> str:
        return self.model

    @property
    def used_llm(self) -> bool:
        return bool(self._api_key)

    def decide(self, system: str, user: str) -> LLMReply:
        """发起一次真实的大模型请求；未配置密钥时抛出 LLMError。"""
        if not self.used_llm:
            raise LLMError("未配置 LLM_API_KEY，无法调用大模型")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
        }
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self._api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # 不要把密钥或响应体拼进错误信息，避免日志泄漏
            raise LLMError("大模型返回 HTTP %s" % exc.code) from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LLMError("大模型请求失败：%s" % type(exc).__name__) from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("大模型响应格式异常") from exc
        if not isinstance(content, str):
            raise LLMError("大模型响应内容不是文本")
        return LLMReply(content=content, model=self.model)


def extract_json(text: str) -> dict:
    """从模型输出中取出第一个 JSON 对象，容忍 Markdown 代码围栏与前后白话。

    解析失败统一抛 LLMError，由 Agent loop 捕获并进入安全降级。
    """
    if not isinstance(text, str):
        raise LLMError("模型输出不是字符串")
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned[3:]
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.split("```", 1)[0].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("模型输出中没有 JSON 对象")
    try:
        obj = json.loads(cleaned[start : end + 1])
    except ValueError as exc:
        raise LLMError("模型输出的 JSON 无法解析") from exc
    if not isinstance(obj, dict):
        raise LLMError("模型输出的 JSON 不是对象")
    return obj
