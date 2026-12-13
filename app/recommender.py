"""推荐引擎：基于内容匹配与规则加权，输出可解释的推荐结果。"""

from pydantic import BaseModel

from app.models import Feedback, Listing, UserPreference

# 各维度权重（总分 100）
W_DESTINATION = 30
W_TAGS = 30
W_PRICE = 20
W_RATING = 10
W_GUESTS = 10

# 反馈分值调整
FEEDBACK_ADJUST = {"favorite": 10, "skip": -5, "dislike": -30}


class ScoreBreakdown(BaseModel):
    """各维度得分明细。"""

    destination: float
    tags: float
    price: float
    rating: float
    guests: float
    feedback: float = 0.0
    total: float


class Recommendation(BaseModel):
    """单条推荐结果。"""

    listing: Listing
    score: float
    reasons: list[str]
    breakdown: ScoreBreakdown
    degraded: bool = False  # 是否为目的地无匹配时的降级推荐


def _city(location: str) -> str:
    """从 '大理·才村' 这类位置串中提取城市。"""
    return location.split("·")[0].strip()


def _score_destination(listing: Listing, pref: UserPreference) -> float:
    if not pref.destination:
        return W_DESTINATION / 2  # 目的地不限，给中性分
    return W_DESTINATION if _city(listing.location) == pref.destination.strip() else 0.0


def _match_tags(listing: Listing, pref: UserPreference) -> list[str]:
    if not pref.tags:
        return []
    wanted = set(pref.tags)
    return [tag for tag in listing.tags if tag in wanted]


def _score_tags(listing: Listing, pref: UserPreference) -> float:
    if not pref.tags:
        return W_TAGS / 2  # 无偏好标签，给中性分
    matched = len(_match_tags(listing, pref))
    return W_TAGS * matched / len(set(pref.tags))


def _score_price(listing: Listing, pref: UserPreference) -> float:
    price = listing.price_per_night
    if price < pref.budget_min:
        return W_PRICE / 2  # 低于预算下限，部分匹配
    if price <= pref.budget_max:
        return float(W_PRICE)
    over = price - pref.budget_max
    return max(0.0, W_PRICE - over / max(pref.budget_max, 1) * W_PRICE)


def _score_rating(listing: Listing) -> float:
    return listing.rating / 5 * W_RATING


def _score_guests(listing: Listing, pref: UserPreference) -> float:
    if listing.max_guests >= pref.guests:
        return float(W_GUESTS)
    return max(0.0, W_GUESTS - (pref.guests - listing.max_guests) * 5)


def _feedback_adjustment(listing_id: int, feedback: list[Feedback] | None) -> float:
    """只按该房源的最新一条反馈计分，避免重复反馈累加。"""
    if not feedback:
        return 0.0
    matched = [f for f in feedback if f.listing_id == listing_id]
    if not matched:
        return 0.0
    return FEEDBACK_ADJUST.get(matched[-1].action, 0)


FEEDBACK_REASON = {
    "favorite": "你收藏过这套房源",
    "skip": "你曾跳过这套房源，已降低优先级",
    "dislike": "你标记过不喜欢，已降低优先级",
}


def _latest_feedback_action(listing_id: int, feedback: list[Feedback] | None) -> str | None:
    """取该房源最新一条反馈的动作类型。"""
    if not feedback:
        return None
    matched = [f for f in feedback if f.listing_id == listing_id]
    return matched[-1].action if matched else None


def _build_reasons(
    listing: Listing,
    pref: UserPreference,
    matched: list[str],
    breakdown: ScoreBreakdown,
    feedback: list[Feedback] | None = None,
) -> list[str]:
    """根据得分明细生成人类可读的推荐理由（最多 3 条）。

    反馈相关理由优先占位，确保用户能看到降权/加权的原因。
    """
    reasons: list[str] = []
    action = _latest_feedback_action(listing.id, feedback)
    if action in FEEDBACK_REASON:
        reasons.append(FEEDBACK_REASON[action])
    if matched:
        reasons.append(f"符合你的{'、'.join(matched[:3])}偏好")
    if breakdown.destination >= W_DESTINATION and pref.destination:
        reasons.append(f"位于你指定的{pref.destination}")
    if breakdown.price >= W_PRICE:
        reasons.append(f"预算内（¥{listing.price_per_night}/晚）")
    if listing.rating >= 4.7:
        reasons.append(f"高分 {listing.rating}")
    if breakdown.guests >= W_GUESTS and pref.guests > 2:
        reasons.append(f"可住 {pref.guests} 人")
    return reasons[:3]


def score_listing(
    listing: Listing,
    pref: UserPreference,
    feedback: list[Feedback] | None = None,
) -> ScoreBreakdown:
    """计算单个房源的得分明细。"""
    d = _score_destination(listing, pref)
    t = _score_tags(listing, pref)
    p = _score_price(listing, pref)
    r = _score_rating(listing)
    g = _score_guests(listing, pref)
    f = _feedback_adjustment(listing.id, feedback)
    # 总分裁剪到 0-100，保持"百分制"语义；breakdown 保留各维度原始分便于调试
    total = max(0.0, min(100.0, d + t + p + r + g + f))
    return ScoreBreakdown(
        destination=d,
        tags=t,
        price=p,
        rating=r,
        guests=g,
        feedback=f,
        total=round(total, 2),
    )


def recommend(
    pref: UserPreference,
    listings: list[Listing],
    limit: int = 10,
    feedback: list[Feedback] | None = None,
    ranker: object | None = None,
) -> list[Recommendation]:
    """按得分降序返回推荐结果。

    目的地是硬约束：指定后只考虑该城市的房源。若该城市无房源，
    则降级为全部房源的热门推荐（按评分降序），并标记 degraded 与提示。

    ranker 为可选模型层（遵循 app.ranking.Ranker 协议）：提供时对规则分
    做融合；不提供时行为与纯规则版完全一致。
    """
    degraded = False
    candidates = listings
    effective_pref = pref
    if pref.destination:
        matched_listings = [
            item for item in listings
            if _city(item.location) == pref.destination.strip()
        ]
        if matched_listings:
            candidates = matched_listings
        else:
            # 冷启动降级：忽略目的地，按评分推荐热门房源
            degraded = True
            candidates = sorted(listings, key=lambda item: item.rating, reverse=True)
            effective_pref = pref.model_copy(update={"destination": ""})

    results: list[Recommendation] = []
    for listing in candidates:
        breakdown = score_listing(listing, effective_pref, feedback)
        score = breakdown.total
        if ranker is not None:
            # 延迟导入：ranking 模块引用本模块的 ScoreBreakdown，避免循环导入
            from app.ranking import blend
            model_score = ranker.score(listing, effective_pref, feedback or [], breakdown)
            score = blend(breakdown.total, model_score)
        matched = _match_tags(listing, effective_pref)
        reasons = _build_reasons(listing, effective_pref, matched, breakdown, feedback)
        if degraded:
            reasons.insert(0, f"未找到「{pref.destination}」的房源，为你推荐热门房源")
        results.append(
            Recommendation(
                listing=listing,
                score=round(score, 2),
                reasons=reasons[:3],
                breakdown=breakdown,
                degraded=degraded,
            )
        )
    if degraded:
        # 已按评分降序，保持该顺序而非重新按得分排序
        return results[:limit]
    results.sort(key=lambda item: item.score, reverse=True)
    return results[:limit]
