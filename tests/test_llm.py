"""大模型客户端测试：验证真实请求结构、响应解析与异常降级。

所有网络交互都在进程内 mock，测试不依赖任何真实 API key 或外网。
"""

import json
import urllib.error

import pytest

from app import llm


class FakeResponse:
    def __init__(self, body: dict):
        self._data = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._data


def test_model_uses_real_chat_completions_request(monkeypatch):
    """配置 key 时必须发真实 chat/completions POST，携带正确消息结构。"""
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {k.lower(): v for k, v in request.headers.items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse(
            {"choices": [{"message": {"content": '{"thought":"ok"}'}}]}
        )

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    model = llm.OpenAIChatModel(
        api_key="sk-test-key",
        base_url="https://api.example.com/v1/",
        model="test-model",
        timeout=7,
    )
    reply = model.decide("系统提示", "用户提示")

    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["method"] == "POST"
    assert captured["headers"]["authorization"] == "Bearer sk-test-key"
    assert captured["body"] == {
        "model": "test-model",
        "messages": [
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "用户提示"},
        ],
        "temperature": 0.2,
    }
    assert captured["timeout"] == 7
    assert reply.content == '{"thought":"ok"}'
    assert reply.model == "test-model"


def test_no_key_is_not_available_and_raises():
    """没有 key 时标记为不可用，调用应明确失败，绝不偷偷联网。"""
    model = llm.OpenAIChatModel(api_key="", base_url="https://api.example.com/v1")
    assert model.used_llm is False
    with pytest.raises(llm.LLMError):
        model.decide("sys", "user")


def test_http_error_becomes_llm_error(monkeypatch):
    """HTTP 失败要转成可降级的 LLMError，且信息中不能泄漏密钥。"""

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    model = llm.OpenAIChatModel(api_key="sk-secret-key")
    with pytest.raises(llm.LLMError) as exc:
        model.decide("sys", "user")
    assert "401" in str(exc.value)
    assert "sk-secret-key" not in str(exc.value)


def test_malformed_response_becomes_llm_error(monkeypatch):
    monkeypatch.setattr(
        llm.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse({"unexpected": "shape"}),
    )
    model = llm.OpenAIChatModel(api_key="sk-test-key")
    with pytest.raises(llm.LLMError):
        model.decide("sys", "user")


def test_extract_json_handles_fences_and_prose():
    text = '好的，结果如下：\n```json\n{"tool": "search_listings", "args": {"limit": 3}}\n```\n希望有帮助。'
    assert llm.extract_json(text)["tool"] == "search_listings"


def test_extract_json_rejects_garbage():
    for text in ["不是 JSON", "```json\n{broken}\n```", "[1, 2, 3]"]:
        with pytest.raises(llm.LLMError):
            llm.extract_json(text)
