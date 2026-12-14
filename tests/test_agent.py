"""Agent loop 测试：多轮轨迹、轮数上限、降级路径与最终排序。"""

import json

from app.agent import (
    AgentContext,
    HeuristicChatModel,
    _tool_rerank_with_itemcf,
    _tool_search_listings,
    run_agent,
)
from app.llm import LLMReply
from app.models import Feedback, UserPreference
from app.seed import load_listings


class ScriptedModel:
    """按脚本返回决策的假模型，用于验证 loop 控制流。"""

    def __init__(self, replies: list[str], used_llm: bool = True):
        self._replies = list(replies)
        self.used_llm = used_llm
        self.name = "scripted"

    def decide(self, system: str, user: str) -> LLMReply:
        if not self._replies:
            raise RuntimeError("脚本已耗尽")
        return LLMReply(content=self._replies.pop(0), model=self.name)


def pref(**kwargs) -> UserPreference:
    return UserPreference(**kwargs)


def test_heuristic_loop_has_full_trace_without_history():
    result = run_agent(
        pref(destination="大理", tags=["湖景"]),
        load_listings(),
        [],
        limit=3,
    )
    assert result.mode == "heuristic"
    assert result.llm_used is False
    assert result.rounds == 2
    assert [step["type"] for step in result.agent_trace] == ["tool", "final"]
    assert result.agent_trace[0]["tool"] == "search_listings"
    assert all(item.listing.location.startswith("大理") for item in result.recommendations)


def test_heuristic_loop_reads_history_when_available():
    feedback = [Feedback(listing_id=1, action="favorite", client_id="c1")]
    result = run_agent(pref(), load_listings(), feedback, limit=3)
    assert result.rounds == 3
    assert result.agent_trace[1]["tool"] == "get_user_feedback"
    assert result.agent_trace[-1]["type"] == "final"


def test_final_ranking_controls_order_and_marks_llm_used():
    model = ScriptedModel(
        [json.dumps({"thought": "按体验排序", "final": {"ranking": [2, 1, 3]}})]
    )
    result = run_agent(pref(), load_listings(), [], limit=3, model=model)
    assert [item.listing.id for item in result.recommendations] == [2, 1, 3]
    assert result.mode == "llm"
    assert result.llm_used is True
    assert result.rounds == 1


def test_invalid_tool_falls_back_to_rules():
    model = ScriptedModel([json.dumps({"thought": "尝试未知工具", "tool": "drop_table"})])
    result = run_agent(pref(), load_listings(), [], limit=3, model=model)
    assert result.fallback is True
    assert result.mode == "fallback"
    assert result.llm_used is False
    assert result.agent_trace[-1]["type"] == "invalid_tool"
    assert len(result.recommendations) == 3


def test_bad_json_falls_back_without_crashing():
    model = ScriptedModel(["这不是 JSON"])
    result = run_agent(pref(), load_listings(), [], limit=3, model=model)
    assert result.fallback is True
    assert result.agent_trace[-1]["type"] == "error"
    assert len(result.recommendations) == 3


def test_max_iterations_is_enforced():
    replies = [
        json.dumps({"thought": "继续检索", "tool": "search_listings", "args": {}})
        for _ in range(5)
    ]
    result = run_agent(
        pref(), load_listings(), [], limit=3, model=ScriptedModel(replies), max_iterations=2
    )
    assert result.rounds == 2
    assert result.fallback is True
    assert result.agent_trace[-1]["type"] == "max_iterations"


def test_fabricated_listing_ids_are_ignored():
    model = ScriptedModel(
        [json.dumps({"thought": "排序", "final": {"ranking": [999999, 3]}})]
    )
    result = run_agent(pref(), load_listings(), [], limit=3, model=model)
    assert result.agent_trace[-1]["ranking"] == [3]
    assert result.recommendations[0].listing.id == 3


def test_search_tool_respects_destination_hard_constraint():
    ctx = AgentContext(pref(), load_listings(), [], 5)
    out = _tool_search_listings(ctx, destination="厦门", limit=5)
    assert out["count"] == 4
    assert all(row["location"].startswith("厦门") for row in out["listings"])


def test_itemcf_tool_ranks_similar_items_higher():
    feedback = [
        Feedback(listing_id=1, action="favorite", client_id="u1"),
        Feedback(listing_id=2, action="favorite", client_id="u1"),
        Feedback(listing_id=1, action="favorite", client_id="u2"),
        Feedback(listing_id=2, action="favorite", client_id="u2"),
    ]
    ctx = AgentContext(pref(), load_listings(), feedback[:2], 3)
    out = _tool_rerank_with_itemcf(
        ctx, all_feedback=feedback, listing_ids=[3, 1, 2], limit=3
    )
    scores = {row["id"]: row["item_cf_score"] for row in out["ranked"]}
    assert scores[1] > scores[3]
    assert scores[2] > scores[3]


def test_recommendations_keep_explanation_structure():
    result = run_agent(pref(), load_listings(), [], limit=5)
    assert result.recommendations
    for item in result.recommendations:
        assert 0 <= item.score <= 100
        assert isinstance(item.reasons, list)
        assert item.breakdown.total >= 0
