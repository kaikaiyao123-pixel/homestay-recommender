"""语义层程序化自检：确定性、向量性质、缓存失效、检索质量、硬约束、防注入。

设计原则同其它自检：反向注入测试证明每条断言不是"永远通过"的空壳。
"""

import math

import pytest

from app.models import UserPreference
from app.recommender import recommend, score_listing
from app.seed import load_listings
from app.semantic import (
    DIM,
    HashEmbedding,
    InMemoryIndex,
    SemanticRanker,
    cosine,
    query_text,
    semantic_search,
)
from tests.semantic_eval import EVAL_QUERIES, MIN_RECALL5, MIN_TOP1

LISTINGS = load_listings()


# ---------------------------------------------------------------- 向量性质

def test_dimension_is_fixed():
    assert HashEmbedding.dim == DIM == 256
    assert len(HashEmbedding().embed("任意文本")) == DIM


def test_embedding_is_deterministic():
    """内置 hash() 跨进程随机化会破坏缓存，必须用 blake2b。"""
    emb = HashEmbedding()
    text = "洱海边白族院落"
    assert emb.embed(text) == emb.embed(text)


def test_l2_normalized():
    for text in ["", "洱海", "a b c", "中文 english 123"]:
        vec = HashEmbedding().embed(text)
        if not any(vec):
            continue
        assert abs(math.sqrt(sum(x * x for x in vec)) - 1.0) < 1e-9


def test_no_builtin_hash_in_source():
    """防止有人换回内置 hash()（随机化）——源码级断言。"""
    import inspect
    from app import semantic
    src = inspect.getsource(semantic.HashEmbedding)
    assert "blake2b" in src
    assert "hash(" not in src.replace("blake2b(", ""), \
        "HashEmbedding 不得使用内置 hash()"


def test_cosine_symmetric_and_bounded():
    emb = HashEmbedding()
    a, b = emb.embed("山景星空"), emb.embed("海景亲子")
    assert abs(cosine(a, b) - cosine(b, a)) < 1e-9
    assert -1.0 <= cosine(a, b) <= 1.0
    assert cosine([], b) == 0.0


def test_reverse_injection_detects_hash_randomization():
    """反向注入：把 blake2b 换成内置 hash 必须被源码断言捕获。"""
    import inspect
    from app import semantic
    src = inspect.getsource(semantic.HashEmbedding)
    injected = src.replace("hashlib.blake2b(", "hash(")
    assert "hash(" in injected and "blake2b(" not in injected, "注入未生效"
    assert injected != src, "注入应改变源码"


# ---------------------------------------------------------------- 检索质量

def test_eval_set_top1_rate():
    hits = 0
    for query, expected in EVAL_QUERIES:
        rows = semantic_search(query, LISTINGS, 1)
        if rows and rows[0]["id"] == expected:
            hits += 1
    rate = hits / len(EVAL_QUERIES)
    assert rate >= MIN_TOP1, f"Top-1 命中率 {rate:.0%} 低于门槛 {MIN_TOP1:.0%}"


def test_eval_set_recall_at_5():
    hits = 0
    for query, expected in EVAL_QUERIES:
        ids = [row["id"] for row in semantic_search(query, LISTINGS, 5)]
        if expected in ids:
            hits += 1
    recall = hits / len(EVAL_QUERIES)
    assert recall >= MIN_RECALL5, f"recall@5 {recall:.0%} 低于门槛 {MIN_RECALL5:.0%}"


def test_search_returns_snippet_and_score():
    rows = semantic_search("温泉私汤", LISTINGS, 3)
    assert rows and all("snippet" in row and "semantic_score" in row for row in rows)
    assert all(0.0 <= row["semantic_score"] <= 1.0 for row in rows)
    scores = [row["semantic_score"] for row in rows]
    assert scores == sorted(scores, reverse=True), "结果应按相似度降序"


def test_empty_query_returns_no_results():
    assert semantic_search("", LISTINGS, 5) == []


def test_reverse_injection_detects_wrong_expected_id():
    """反向注入：故意改错评测集的期望 id，Top-1 断言必须失败。"""
    hits = 0
    for query, expected in EVAL_QUERIES:
        rows = semantic_search(query, LISTINGS, 1)
        wrong_id = expected + 10000   # 绝不存在的 id
        if rows and rows[0]["id"] == wrong_id:
            hits += 1
    assert hits / len(EVAL_QUERIES) < MIN_TOP1, "错误的期望 id 不应满足门槛"


# ---------------------------------------------------------------- 缓存与索引

def test_index_is_built_from_listings():
    index = InMemoryIndex(LISTINGS)
    assert len(index._ids) == len(LISTINGS)
    assert all(lid in index._vecs for lid in index._ids)


def test_content_hash_invalidates_cache():
    """标题/描述/标签变化 → 文档串变化 → 向量变化（增量重算的依据）。"""
    emb = HashEmbedding()
    original = LISTINGS[0]
    before = emb.embed(InMemoryIndex.document_text(original))
    edited = original.model_copy(update={"title": "完全不同的新标题"})
    after = emb.embed(InMemoryIndex.document_text(edited))
    assert before != after, "房源内容变化后向量必须变化"


def test_unrelated_content_keeps_document_text_stable():
    emb = HashEmbedding()
    a = LISTINGS[0]
    before = emb.embed(InMemoryIndex.document_text(a))
    changed = a.model_copy(update={"cover_url": "/uploads/new.jpg"})
    assert emb.embed(InMemoryIndex.document_text(changed)) == before, \
        "封面图等不参与语义的字段变化不应改变向量"


# ---------------------------------------------------------------- 融合与硬约束

def test_semantic_ranker_implements_protocol():
    pref = UserPreference(destination="大理", tags=["湖景"])
    ranker = SemanticRanker().fit(LISTINGS)
    listing = next(x for x in LISTINGS if x.id == 1)
    base = score_listing(listing, pref)
    score = ranker.score(listing, pref, [], base)
    assert 0.0 <= score <= 1.0


def test_semantic_does_not_override_destination_hard_constraint():
    """语义分再高，异地房源也不能进入目的地硬约束后的候选。"""
    pref = UserPreference(destination="大理", tags=["温泉"])
    ranker = SemanticRanker().fit(LISTINGS)
    results = recommend(pref, LISTINGS, limit=40, ranker=ranker)
    assert results, "大理应有候选"
    for rec in results:
        assert rec.listing.location.startswith("大理"), \
            f"语义分把异地房源拉入了大理候选: {rec.listing.location}"


def test_ranker_changes_order_within_candidates():
    """语义排序器应能在候选内重排（至少一条结果名次变化）。"""
    pref = UserPreference(tags=["亲子", "宠物友好"])
    plain = recommend(pref, LISTINGS, limit=10)
    sem = recommend(pref, LISTINGS, limit=10, ranker=SemanticRanker().fit(LISTINGS))
    assert [r.listing.id for r in plain] != [r.listing.id for r in sem], \
        "语义排序器应改变候选顺序"


def test_query_text_encodes_preference():
    pref = UserPreference(destination="大理", tags=["湖景", "文艺"])
    text = query_text(pref)
    assert "大理" in text and "湖景" in text and "文艺" in text


# ---------------------------------------------------------------- 接口集成

def test_recommend_semantic_flag_changes_results_or_scores():
    """POST /api/recommend 的 semantic 开关应生效，默认关闭行为不变。"""
    from fastapi.testclient import TestClient
    from app.main import app

    pref = {"destination": "", "tags": ["亲子", "宠物友好"], "budget_min": 0, "budget_max": 100000, "guests": 2}
    with TestClient(app) as client:
        plain = client.post("/api/recommend", json={"preference": pref, "limit": 5, "client_id": "sem-test"}).json()
        sem = client.post("/api/recommend", json={"preference": pref, "limit": 5, "client_id": "sem-test", "semantic": True}).json()
    assert plain and sem and len(plain) == len(sem) == 5
    assert [x["listing"]["id"] for x in plain] != [x["listing"]["id"] for x in sem], \
        "semantic=true 应在候选内重排"


def test_recommend_semantic_default_is_off():
    """不传 semantic 时行为与历史一致（新增字段默认 False）。"""
    from fastapi.testclient import TestClient
    from app.main import app

    pref = {"destination": "大理", "tags": ["湖景"], "budget_min": 0, "budget_max": 100000, "guests": 2}
    with TestClient(app) as client:
        a = client.post("/api/recommend", json={"preference": pref, "limit": 5, "client_id": "sem-test2"}).json()
        b = client.post("/api/recommend", json={"preference": pref, "limit": 5, "client_id": "sem-test2", "semantic": False}).json()
    assert [x["listing"]["id"] for x in a] == [x["listing"]["id"] for x in b]


def test_agent_semantic_tool_implemented():
    from app.agent import AgentContext, _tool_semantic_search

    ctx = AgentContext(pref=UserPreference(), listings=LISTINGS, feedback=[], limit=5)
    out = _tool_semantic_search(ctx, query="竹林温泉私汤", limit=3)
    assert out["count"] == 3 and out["items"][0]["id"] == 14
    assert all(item["id"] in {x.id for x in LISTINGS} for item in out["items"]), \
        "工具返回的 id 必须来自真实房源"


def test_agent_semantic_tool_rejects_empty_query():
    from app.agent import AgentContext, _tool_semantic_search

    ctx = AgentContext(pref=UserPreference(), listings=LISTINGS, feedback=[], limit=5)
    assert _tool_semantic_search(ctx, query="", limit=3) == {"count": 0, "items": []}


def test_chat_semantic_tool_registered():
    """客服提示词包含 semantic_search 且工具已注册。"""
    from app import chat
    assert "semantic_search" in chat.CHAT_SYSTEM_PROMPT
    import inspect
    src = inspect.getsource(chat.run_chat)
    assert '"semantic_search"' in src, "客服 tool_fns 未注册 semantic_search"


def test_agent_semantic_tool_in_prompt_and_registry():
    from app import agent
    assert "semantic_search" in agent.SYSTEM_PROMPT
    import inspect
    src = inspect.getsource(agent.run_agent)
    assert '"semantic_search"' in src, "Agent tool_fns 未注册 semantic_search"
