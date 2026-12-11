"""推荐引擎单元测试。"""

from app.models import Feedback, Listing, UserPreference
from app.recommender import (
    W_DESTINATION,
    W_GUESTS,
    W_PRICE,
    W_TAGS,
    _match_tags,
    _score_destination,
    _score_guests,
    _score_price,
    recommend,
    score_listing,
)
from app.seed import load_listings


def mk_listing(listing_id: int, **kwargs) -> Listing:
    base = dict(
        id=listing_id,
        title=f"房源{listing_id}",
        location="大理·才村",
        price_per_night=400,
        rating=4.6,
        tags=["海景"],
        max_guests=2,
        bedrooms=1,
    )
    base.update(kwargs)
    return Listing(**base)


def test_destination_match():
    pref = UserPreference(destination="大理")
    assert _score_destination(mk_listing(1, location="大理·喜洲"), pref) == W_DESTINATION
    assert _score_destination(mk_listing(2, location="厦门·鼓浪屿"), pref) == 0.0


def test_destination_unspecified_is_neutral():
    pref = UserPreference(destination="")
    assert _score_destination(mk_listing(1), pref) == W_DESTINATION / 2


def test_tag_match_ratio():
    pref = UserPreference(tags=["海景", "泳池"])
    l1 = mk_listing(1, tags=["海景", "泳池"])
    l2 = mk_listing(2, tags=["海景", "独栋"])
    assert _match_tags(l1, pref) == ["海景", "泳池"]
    assert _match_tags(l2, pref) == ["海景"]
    assert score_listing(l1, pref).tags == W_TAGS
    assert score_listing(l2, pref).tags == W_TAGS / 2


def test_price_scoring():
    pref = UserPreference(budget_min=300, budget_max=500)
    assert _score_price(mk_listing(1, price_per_night=400), pref) == W_PRICE
    assert _score_price(mk_listing(2, price_per_night=200), pref) == W_PRICE / 2
    assert _score_price(mk_listing(3, price_per_night=600), pref) < W_PRICE


def test_guest_scoring():
    pref = UserPreference(guests=4)
    assert _score_guests(mk_listing(1, max_guests=4), pref) == W_GUESTS
    assert _score_guests(mk_listing(2, max_guests=2), pref) < W_GUESTS


def test_recommend_sorted_and_limited():
    pref = UserPreference(destination="大理", tags=["湖景", "文艺"], budget_max=600)
    results = recommend(pref, load_listings(), limit=5)
    assert len(results) == 4  # 大理共 4 条房源
    scores = [item.score for item in results]
    assert scores == sorted(scores, reverse=True), "结果必须按得分降序"


def test_destination_is_hard_constraint():
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=100000)
    results = recommend(pref, load_listings(), limit=40)
    assert results
    for item in results:
        assert item.listing.location.startswith("大理"), "指定目的地后不得混入异地房源"


def test_recommend_reasons_present():
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=600)
    results = recommend(pref, load_listings(), limit=1)
    reasons = results[0].reasons
    assert reasons, "高分推荐应包含理由"
    assert any("偏好" in r or "预算" in r or "大理" in r for r in reasons)


def test_feedback_lowers_score():
    target = mk_listing(1, tags=["海景"])
    pref = UserPreference(tags=["海景"])
    base = score_listing(target, pref).total
    with_dislike = score_listing(target, pref, [Feedback(listing_id=1, action="dislike")]).total
    assert with_dislike < base
    with_favorite = score_listing(target, pref, [Feedback(listing_id=1, action="favorite")]).total
    assert with_favorite > base


def test_score_stays_within_0_to_100():
    """反馈调整后得分必须保持在 0-100 百分制内。"""
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=100000)
    listing = load_listings()[0]
    favorite = score_listing(listing, pref, [Feedback(listing_id=1, action="favorite")])
    dislike = score_listing(listing, pref, [Feedback(listing_id=1, action="dislike")])
    assert 0 <= favorite.total <= 100
    assert 0 <= dislike.total <= 100


def test_score_clamped_at_upper_bound():
    """满分房源收藏后应为 100，不超过上限。"""
    pref = UserPreference(destination="大理", tags=["湖景", "文艺", "独栋", "停车"], budget_max=100000)
    listing = load_listings()[0]
    result = score_listing(listing, pref, [Feedback(listing_id=1, action="favorite")])
    assert result.total == 100


def test_score_distinguishable_after_clamp():
    """裁剪后不同基础分的房源仍可区分（未同时触顶）。"""
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=100000)
    results = recommend(pref, load_listings(), limit=4,
                        feedback=[Feedback(listing_id=1, action="favorite")])
    scores = [item.score for item in results]
    assert len(set(scores)) > 1, "裁剪不应让所有房源得分相同"


def test_feedback_reason_visible_for_high_score_listing():
    """高分房源被 dislike 后，降权理由仍须出现在推荐理由中。"""
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=100000)
    results = recommend(
        pref, load_listings(), limit=4,
        feedback=[Feedback(listing_id=1, action="dislike")],
    )
    target = next(item for item in results if item.listing.id == 1)
    assert any("不喜欢" in r for r in target.reasons), \
        f"降权理由缺失: {target.reasons}"


def test_feedback_reason_distinguishes_actions():
    """skip 与 dislike 的理由文案应可区分。"""
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=100000)
    for action, keyword in [("skip", "跳过"), ("dislike", "不喜欢"), ("favorite", "收藏")]:
        results = recommend(
            pref, load_listings(), limit=4,
            feedback=[Feedback(listing_id=1, action=action)],
        )
        target = next(item for item in results if item.listing.id == 1)
        assert any(keyword in r for r in target.reasons), \
            f"{action} 的理由应含'{keyword}': {target.reasons}"


def test_cold_start_degrades_to_popular():
    """目的地无匹配时降级为热门房源，并给出提示。"""
    pref = UserPreference(destination="北极", tags=[], budget_max=100000)
    results = recommend(pref, load_listings(), limit=5)
    assert len(results) == 5
    assert all(item.degraded for item in results), "降级结果应标记 degraded"
    assert "北极" in results[0].reasons[0], "理由中应说明降级原因"
    # 降级后按评分降序
    ratings = [item.listing.rating for item in results]
    assert ratings == sorted(ratings, reverse=True)


def test_no_degrade_when_destination_exists():
    """目的地有匹配时不应触发降级。"""
    pref = UserPreference(destination="大理", tags=[], budget_max=100000)
    results = recommend(pref, load_listings(), limit=5)
    assert results
    assert all(not item.degraded for item in results)


def test_breakdown_sums_to_total():
    pref = UserPreference(destination="大理", tags=["湖景"], budget_max=600)
    listing = load_listings()[0]
    breakdown = score_listing(listing, pref)
    parts = (
        breakdown.destination
        + breakdown.tags
        + breakdown.price
        + breakdown.rating
        + breakdown.guests
        + breakdown.feedback
    )
    assert abs(parts - breakdown.total) < 0.01
