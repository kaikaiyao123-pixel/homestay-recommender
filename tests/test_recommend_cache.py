"""推荐结果进程内缓存守护：命中/失效/余量实时/LRU/TTL/深拷贝/反向注入。"""
import time
from pathlib import Path

from fastapi.testclient import TestClient

import app.ai_api as ai_api
from app.main import app
from app.models import UserPreference
from app.recommend_cache import RecommendCache

ROOT = Path(__file__).resolve().parent.parent
CLIENT = TestClient(app)
BODY = {"preference": {"destination": "大理", "tags": ["海景"]}, "limit": 10}


def _post(**overrides):
    payload = {**BODY, **overrides}
    return CLIENT.post("/api/recommend", json=payload)


def test_recommend_cache_hit_returns_equivalent_result():
    """相同偏好连续请求：第二次命中缓存，结果与首次逐项等价。"""
    ai_api.CACHE.clear()
    r1 = _post()
    s1 = ai_api.CACHE.stats()
    r2 = _post()
    s2 = ai_api.CACHE.stats()
    assert r1.status_code == r2.status_code == 200
    assert r1.json() == r2.json()
    assert s1["misses"] == 1 and s1["hits"] == 0
    assert s2["hits"] == 1 and s2["misses"] == 1


def test_recommend_cache_hit_still_refreshes_live_availability(monkeypatch):
    """缓存命中后仍逐次注入实时余量与封面（绝不随排序结果缓存）。"""
    ai_api.CACHE.clear()
    calls = []
    original = ai_api._recommendations_with_rooms

    def spy(items):
        calls.append([it.listing.id for it in items])
        return original(items)

    monkeypatch.setattr(ai_api, "_recommendations_with_rooms", spy)
    _post()
    _post()
    assert len(calls) == 2, "每次请求都必须重新注入实时余量/封面"
    assert ai_api.CACHE.stats()["hits"] == 1


def test_recommend_cache_skips_semantic_fit_on_hit(monkeypatch):
    """语义模式命中缓存时跳过 SemanticRanker().fit()（原 1.8s 基线主开销）。"""
    ai_api.CACHE.clear()
    fits = []
    original_fit = ai_api.SemanticRanker.fit

    def spy_fit(self, *args, **kwargs):
        fits.append(1)
        return original_fit(self, *args, **kwargs)

    monkeypatch.setattr(ai_api.SemanticRanker, "fit", spy_fit)
    _post(semantic=True)
    _post(semantic=True)
    assert len(fits) == 1, "语义向量拟合应只发生一次，命中缓存直接复用排序结果"


def test_recommend_cache_key_includes_feedback_and_identity():
    """缓存键含 feedback 指纹与 client_id：身份/反馈变化即独立失效。"""
    pref = UserPreference(destination="大理", tags=["海景"])
    fb = []
    k1 = RecommendCache.make_key(pref, 10, False, "u_1", fb)
    k2 = RecommendCache.make_key(pref, 10, False, "u_2", fb)
    assert k1 != k2, "不同用户不得共享缓存"
    from app.models import Feedback
    fb2 = [Feedback(listing_id=1, action="dislike", reason="", client_id="u_1")]
    k3 = RecommendCache.make_key(pref, 10, False, "u_1", fb2)
    assert k1 != k3, "反馈变化必须使缓存键变化"
    # preference / limit / semantic 任一变化也各自独立
    assert k1 != RecommendCache.make_key(pref, 5, False, "u_1", fb)
    assert k1 != RecommendCache.make_key(pref, 10, True, "u_1", fb)
    assert k1 != RecommendCache.make_key(
        UserPreference(destination="大理", tags=["湖景"]), 10, False, "u_1", fb)


def test_recommend_cache_deepcopy_isolation():
    """存取深拷贝：调用方就地修改返回值不污染缓存。"""
    cache = RecommendCache(ttl=60, max_entries=4)
    payload = [{"listing": {"id": 1, "available_rooms": 3}, "score": 9.5}]
    cache.set(("k",), payload)
    got = cache.get(("k",))
    got[0]["listing"]["available_rooms"] = 0
    again = cache.get(("k",))
    assert again[0]["listing"]["available_rooms"] == 3


def test_recommend_cache_lru_bound_and_ttl():
    """有界 LRU 不超上限；TTL 过期后返回 None。"""
    cache = RecommendCache(ttl=0.05, max_entries=2)
    cache.set(("a",), 1)
    cache.set(("b",), 2)
    cache.set(("c",), 3)
    assert cache.stats()["size"] == 2
    assert cache.get(("a",)) is None, "最久未用的 a 应被淘汰"
    assert cache.get(("c",)) == 3
    time.sleep(0.08)
    assert cache.get(("c",)) is None, "TTL 过期应失效"


def test_recommend_cache_wired_in_route():
    """源码守护：/api/recommend 必须走 CACHE.get / CACHE.set。"""
    src = (ROOT / "app" / "ai_api.py").read_text(encoding="utf-8")
    assert "results = CACHE.get(key)" in src
    assert "CACHE.set(key, results)" in src


def test_recommend_cache_reverse_injection():
    """反向注入：移除 CACHE.get 后，源码守护断言必须变红。"""
    src = (ROOT / "app" / "ai_api.py").read_text(encoding="utf-8")
    broken = src.replace("results = CACHE.get(key)", "results = None", 1)
    assert broken != src
    assert "results = CACHE.get(key)" not in broken
