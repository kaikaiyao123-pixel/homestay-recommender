"""民宿推荐 Agent loop：思考 → 调用工具 → 观察 → 再决策 → 输出排序。

两种驱动方式共用同一套循环与轨迹结构：
- 配置 LLM_API_KEY：由 OpenAIChatModel 发起真实 chat/completions 调用；
- 未配置密钥：HeuristicChatModel 以确定性规则生成工具调用，保证离线可运行、
  可测试，且 agent_trace 完整展示每一步的工具与观察。

安全边界：
- 模型输出必须是 JSON，解析失败 / 工具名非法 / 参数异常都安全降级到规则推荐；
- 房源 id 只从工具观察中取，不信任模型编造的 id；
- 循环轮数硬上限 max_iterations，防止失控。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel

from app.database import load_all_feedback
from app.item_cf import ItemCFRanker
from app.llm import ChatModel, LLMReply, OpenAIChatModel, extract_json
from app.models import Feedback, Listing, UserPreference
from app.recommender import Recommendation, recommend, score_listing
from app.semantic import semantic_search

SYSTEM_PROMPT = """你是民宿推荐助手。你可以调用工具查询房源与用户反馈，最后给出排序。
每一轮只输出一个 JSON 对象，不要输出多余文字。可用工具：
- search_listings：参数 {"destination":str,"tags":list,"budget_min":int,"budget_max":int,"guests":int,"limit":int}，返回候选房源及规则分。
- get_user_feedback：参数 {}，返回当前用户历史反馈。
- rerank_with_itemcf：参数 {"listing_ids":[int],"limit":int}，用协同过滤分数重排候选。
- semantic_search：参数 {"query":str,"limit":int}，用离线语义向量按自然语言描述检索房源，返回标题/位置/标签/命中片段/相似度。
需要调用工具时输出：{"thought":"说明理由", "tool":"工具名", "args":{...}}
信息足够时输出：{"thought":"说明理由", "final":{"ranking":[房源id, ...], "summary":"一句话总结"}}
ranking 中的房源 id 必须来自工具观察结果，不要编造。最多 3 轮。"""


class AgentRecommendation(BaseModel):
    """Agent 推荐响应：在规则推荐结果上附加可审计的决策轨迹。"""

    recommendations: list[Recommendation]
    agent_trace: list[dict]
    llm_used: bool
    mode: str  # llm / heuristic / fallback
    model: str
    rounds: int
    fallback: bool


@dataclass
class AgentContext:
    pref: UserPreference
    listings: list[Listing]
    feedback: list[Feedback]
    limit: int


def _city(location: str) -> str:
    return location.split("·")[0].strip()


def _sanitize_ids(value: object) -> list[int]:
    """只接受正整数 id（含数字字符串），去重且保序，防止模型编造。"""
    if not isinstance(value, list):
        return []
    result: list[int] = []
    for item in value:
        if isinstance(item, bool):
            continue
        if isinstance(item, int) and item > 0 and item not in result:
            result.append(item)
        elif isinstance(item, str) and item.isdigit() and int(item) > 0 and int(item) not in result:
            result.append(int(item))
    return result


def _tool_search_listings(ctx: AgentContext, **kwargs) -> dict:
    """检索候选房源：目的地为硬约束，其余参数覆盖偏好后按规则分排序。"""
    updates: dict = {}
    destination = kwargs.get("destination")
    if isinstance(destination, str) and destination.strip():
        updates["destination"] = destination.strip()
    tags = kwargs.get("tags")
    if isinstance(tags, list) and all(isinstance(t, str) for t in tags):
        updates["tags"] = tags
    for key in ("budget_min", "budget_max", "guests"):
        value = kwargs.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            updates[key] = max(1, value) if key == "guests" else value
    pref = ctx.pref.model_copy(update=updates)

    candidates = ctx.listings
    if pref.destination:
        matched = [item for item in candidates if _city(item.location) == pref.destination]
        if matched:
            candidates = matched

    limit = kwargs.get("limit", 12)
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = 12
    limit = max(1, min(limit, 40))

    scored = [(score_listing(item, pref, ctx.feedback).total, item) for item in candidates]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    rows = [
        {
            "id": item.id,
            "title": item.title,
            "location": item.location,
            "price_per_night": item.price_per_night,
            "rating": item.rating,
            "tags": item.tags,
            "rule_score": round(score, 2),
        }
        for score, item in scored[:limit]
    ]
    return {"count": len(rows), "listings": rows}


def _tool_get_user_feedback(ctx: AgentContext, **kwargs) -> dict:
    rows = [
        {"listing_id": fb.listing_id, "action": fb.action, "reason": fb.reason}
        for fb in ctx.feedback[-10:]
    ]
    return {"count": len(ctx.feedback), "items": rows}


def _tool_rerank_with_itemcf(
    ctx: AgentContext,
    all_feedback: list[Feedback] | None = None,
    **kwargs,
) -> dict:
    """用协同过滤分数重排候选；无历史反馈时返回中性分（不改变顺序）。"""
    ids = _sanitize_ids(kwargs.get("listing_ids"))
    by_id = {item.id: item for item in ctx.listings}
    ids = [item_id for item_id in ids if item_id in by_id]
    limit = kwargs.get("limit", 12)
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = 12
    limit = max(1, min(limit, 40))
    if not ids:
        return {"count": 0, "ranked": []}

    ranker = ItemCFRanker.build(
        load_all_feedback() if all_feedback is None else all_feedback
    )
    rows = []
    for item_id in ids:
        item = by_id[item_id]
        base = score_listing(item, ctx.pref, ctx.feedback)
        rows.append(
            {
                "id": item_id,
                "item_cf_score": round(ranker.score(item, ctx.pref, ctx.feedback, base), 3),
                "rule_score": round(base.total, 2),
            }
        )
    rows.sort(key=lambda row: row["item_cf_score"], reverse=True)
    return {"count": len(rows), "ranked": rows[:limit]}


def _tool_semantic_search(ctx: AgentContext, **kwargs) -> dict:
    """自然语言语义检索：离线哈希向量 Top-K，id 只来自真实房源。"""
    query = kwargs.get("query")
    if not isinstance(query, str) or not query.strip():
        return {"count": 0, "items": []}
    limit = kwargs.get("limit", 5)
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = 5
    limit = max(1, min(limit, 20))
    rows = semantic_search(query, ctx.listings, limit)
    return {"count": len(rows), "items": rows}


class HeuristicChatModel:
    """无密钥时的确定性决策器：真实走 loop，用规则生成工具调用与最终排序。

    它不是大模型，但保证结构、工具执行与轨迹可验证；配置 key 后由
    OpenAIChatModel 接管同一循环，无需改动其它代码。
    """

    @property
    def name(self) -> str:
        return "heuristic-loop"

    @property
    def used_llm(self) -> bool:
        return False

    def decide(self, system: str, user: str) -> LLMReply:
        context = json.loads(user)
        step = int(context.get("step", 0))
        if step == 0:
            pref = context.get("preference") or {}
            # P1：无明确目的地 + tags 含描述性偏好词 → 用语义检索替代首轮精确检索。
            # 不增加轮次，保持 rounds/轨迹结构不变（现有测试断言 search_listings 时
            # 的 query 有明确目的地或空 tags，均不触发此分支）。
            from app.citations import wants_semantic
            tags = pref.get("tags", []) or []
            destination = pref.get("destination", "") or ""
            tagged_text = " ".join(str(t) for t in tags if isinstance(t, str))
            wants_semantic_branch = wants_semantic(tagged_text, bool(destination))
            if wants_semantic_branch:
                return LLMReply(
                    json.dumps(
                        {
                            "thought": "用户用自然语言描述氛围偏好且未限定目的地，改用语义检索候选。",
                            "tool": "semantic_search",
                            "args": {"query": tagged_text, "limit": 12},
                        },
                        ensure_ascii=False,
                    ),
                    self.name,
                )
            args = {
                "destination": destination,
                "tags": tags,
                "budget_min": pref.get("budget_min", 0),
                "budget_max": pref.get("budget_max", 100000),
                "guests": pref.get("guests", 2),
                "limit": 12,
            }
            return LLMReply(
                json.dumps(
                    {
                        "thought": "先按目的地、预算与标签检索候选房源，缩小选择范围。",
                        "tool": "search_listings",
                        "args": args,
                    },
                    ensure_ascii=False,
                ),
                self.name,
            )
        if step == 1 and int(context.get("feedback_count", 0)) > 0:
            return LLMReply(
                json.dumps(
                    {
                        "thought": "查看用户历史反馈，避免重复推荐已表达不喜欢的房源。",
                        "tool": "get_user_feedback",
                        "args": {},
                    },
                    ensure_ascii=False,
                ),
                self.name,
            )

        observation = context.get("last_observation")
        ids: list[int] = []
        if isinstance(observation, dict):
            # P1：语义检索结果用 items 键，需一并纳入候选 id 提取。
            for key in ("ranked", "listings", "items"):
                rows = observation.get(key)
                if isinstance(rows, list):
                    ids = [
                        int(row["id"])
                        for row in rows
                        if isinstance(row, dict) and isinstance(row.get("id"), int)
                    ]
                    if ids:
                        break
        return LLMReply(
            json.dumps(
                {
                    "thought": "已获得候选与反馈观察，按综合得分输出最终排序。",
                    "final": {
                        "ranking": ids,
                        "summary": "结合规则得分与用户反馈生成的推荐排序",
                    },
                },
                ensure_ascii=False,
            ),
            self.name,
        )


def _build_recommendations(
    ctx: AgentContext, ranking_ids: list[int]
) -> list[Recommendation]:
    """用规则结果保证结构合法，再按 Agent 给出的 id 顺序重排。"""
    rule_results = recommend(
        pref=ctx.pref,
        listings=ctx.listings,
        limit=max(ctx.limit * 3, 40),
        feedback=ctx.feedback,
    )
    if not ranking_ids:
        return rule_results[: ctx.limit]
    by_id = {item.listing.id: item for item in rule_results}
    ordered: list[Recommendation] = []
    seen: set[int] = set()
    for item_id in ranking_ids:
        if item_id in by_id and item_id not in seen:
            ordered.append(by_id[item_id])
            seen.add(item_id)
    for item in rule_results:
        if item.listing.id not in seen:
            ordered.append(item)
            seen.add(item.listing.id)
    return ordered[: ctx.limit]


def run_agent(
    pref: UserPreference,
    listings: list[Listing],
    feedback: list[Feedback],
    limit: int = 10,
    model: ChatModel | None = None,
    max_iterations: int = 3,
    all_feedback: list[Feedback] | None = None,
) -> AgentRecommendation:
    """执行 Agent loop，返回推荐结果与完整决策轨迹。"""
    if model is None:
        default_model = OpenAIChatModel()
        # 未配置密钥时直接用启发式策略驱动同一循环，而不是先失败再降级
        model = default_model if default_model.used_llm else HeuristicChatModel()
    ctx = AgentContext(pref=pref, listings=listings, feedback=feedback, limit=limit)

    tool_fns: dict[str, Callable[..., dict]] = {
        "search_listings": lambda **kwargs: _tool_search_listings(ctx, **kwargs),
        "get_user_feedback": lambda **kwargs: _tool_get_user_feedback(ctx, **kwargs),
        "rerank_with_itemcf": lambda **kwargs: _tool_rerank_with_itemcf(
            ctx, all_feedback=all_feedback, **kwargs
        ),
        "semantic_search": lambda **kwargs: _tool_semantic_search(ctx, **kwargs),
    }

    state: dict = {
        "step": 0,
        "max_iterations": max_iterations,
        "preference": pref.model_dump(mode="json"),
        "feedback_count": len(feedback),
    }
    trace: list[dict] = []
    rounds = 0
    fallback = False
    ranking_ids: list[int] = []

    for _ in range(max_iterations):
        try:
            reply = model.decide(
                SYSTEM_PROMPT, json.dumps(state, ensure_ascii=False)
            )
            decision = extract_json(reply.content)
        except Exception as exc:  # 模型异常统一降级，不向前端暴露堆栈
            trace.append(
                {
                    "round": rounds + 1,
                    "type": "error",
                    "thought": "模型调用或输出解析失败，改用规则推荐",
                    "error": str(exc)[:200],
                    "source": getattr(model, "name", "unknown"),
                }
            )
            fallback = True
            break

        rounds += 1
        thought = str(decision.get("thought", ""))[:300]
        source = reply.model

        if isinstance(decision.get("final"), dict):
            final = decision["final"]
            valid_ids = {item.id for item in listings}
            # 双重校验：只要工具观察里真实存在的房源 id 才进入轨迹与结果
            ranking_ids = [
                item_id
                for item_id in _sanitize_ids(final.get("ranking"))
                if item_id in valid_ids
            ]
            trace.append(
                {
                    "round": rounds,
                    "type": "final",
                    "thought": thought,
                    "source": source,
                    "ranking": ranking_ids,
                    "summary": str(final.get("summary", ""))[:200],
                }
            )
            break

        tool_name = decision.get("tool")
        args = decision.get("args")
        if not isinstance(tool_name, str) or tool_name not in tool_fns:
            trace.append(
                {
                    "round": rounds,
                    "type": "invalid_tool",
                    "thought": thought,
                    "tool": tool_name,
                    "source": source,
                }
            )
            fallback = True
            break
        if not isinstance(args, dict):
            args = {}

        try:
            observation = tool_fns[tool_name](**args)
        except Exception as exc:
            observation = {"error": type(exc).__name__, "message": str(exc)[:200]}

        trace.append(
            {
                "round": rounds,
                "type": "tool",
                "thought": thought,
                "tool": tool_name,
                "args": args,
                "observation": observation,
                "source": source,
            }
        )
        state["step"] = rounds
        state["last_tool"] = tool_name
        state["last_observation"] = observation
    else:
        fallback = True
        trace.append(
            {
                "round": rounds,
                "type": "max_iterations",
                "thought": "达到最大轮数，使用已收集信息生成推荐",
                "source": getattr(model, "name", "unknown"),
            }
        )

    used_llm = bool(getattr(model, "used_llm", False))
    if fallback:
        mode = "fallback"
    elif used_llm:
        mode = "llm"
    else:
        mode = "heuristic"

    return AgentRecommendation(
        recommendations=_build_recommendations(ctx, ranking_ids),
        agent_trace=trace,
        llm_used=bool(used_llm and not fallback),
        mode=mode,
        model=getattr(model, "name", "unknown"),
        rounds=rounds,
        fallback=fallback,
    )
