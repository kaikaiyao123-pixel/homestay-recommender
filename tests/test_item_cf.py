"""ItemCF 协同过滤模型层测试：相似度、冷启动、融合方向。"""

from app.item_cf import ACTION_VALUE, NEUTRAL_SCORE, ItemCFRanker
from app.models import Feedback, Listing, UserPreference
from app.recommender import score_listing


def fb(client: str, listing_id: int, action: str) -> Feedback:
    return Feedback(listing_id=listing_id, action=action, client_id=client)


def listing(listing_id: int) -> Listing:
    return Listing(
        id=listing_id, title=f"房源{listing_id}", location="大理·才村",
        price_per_night=400, rating=4.6, tags=["海景"], max_guests=2,
    )


def test_similarity_symmetric_and_self():
    all_fb = [
        fb("a", 1, "favorite"), fb("a", 2, "favorite"),
        fb("b", 1, "favorite"), fb("b", 2, "favorite"),
    ]
    r = ItemCFRanker(all_fb)
    assert r.similarity(1, 1) == 1.0
    assert abs(r.similarity(1, 2) - r.similarity(2, 1)) < 1e-9
    assert r.similarity(1, 2) > 0.9  # 被同样用户同样评分 → 高度相似


def test_no_common_users_is_zero():
    r = ItemCFRanker([fb("a", 1, "favorite"), fb("b", 2, "favorite")])
    assert r.similarity(1, 2) == 0.0


def test_cold_start_user_no_history():
    r = ItemCFRanker([fb("a", 1, "favorite"), fb("a", 2, "favorite")])
    pref = UserPreference(destination="大理", tags=["海景"])
    score = r.score(listing(2), pref, [], score_listing(listing(2), pref))
    assert score == NEUTRAL_SCORE


def test_cold_start_no_similar_items():
    r = ItemCFRanker([fb("a", 1, "favorite"), fb("b", 9, "favorite")])
    pref = UserPreference(destination="大理", tags=["海景"])
    score = r.score(
        listing(1), pref,
        [fb("newuser", 5, "favorite")],  # 用户交互过房源5，与1无共同用户
        score_listing(listing(1), pref),
    )
    assert score == NEUTRAL_SCORE


def test_favorite_similar_item_boosts_score():
    all_fb = [
        fb("a", 1, "favorite"), fb("a", 2, "favorite"),
        fb("b", 1, "favorite"), fb("b", 2, "favorite"),
    ]
    r = ItemCFRanker(all_fb)
    pref = UserPreference(destination="大理", tags=["海景"])
    base = score_listing(listing(2), pref)
    boosted = r.score(listing(2), pref, [fb("a", 1, "favorite")], base)
    assert boosted > 0.5  # 用户收藏了相似房源 → 模型分高于中性


def test_dislike_similar_item_lowers_score():
    all_fb = [
        fb("a", 1, "favorite"), fb("a", 2, "favorite"),
        fb("b", 1, "favorite"), fb("b", 2, "favorite"),
    ]
    r = ItemCFRanker(all_fb)
    pref = UserPreference(destination="大理", tags=["海景"])
    base = score_listing(listing(2), pref)
    lowered = r.score(listing(2), pref, [fb("a", 1, "dislike")], base)
    assert lowered < 0.5  # 用户不喜欢相似房源 → 模型分低于中性


def test_invalid_action_ignored():
    assert "unknown" not in ACTION_VALUE
    r = ItemCFRanker([fb("a", 1, "unknown")])
    assert r.item_users == {}  # 非法行为不进入矩阵


def test_latest_feedback_wins_in_memory():
    """同一用户+房源重复构造时，以最新一条为准。"""
    r = ItemCFRanker([fb("a", 1, "favorite"), fb("a", 1, "dislike")])
    assert r.user_items["a"][1] == ACTION_VALUE["dislike"]


def test_itemcf_through_recommend_changes_ranking():
    """ItemCF 作为 ranker 注入 recommend 后应改变分数，且保持结果结构合法。"""
    from app.ranking import blend
    from app.recommender import recommend

    all_fb = [
        fb("a", 1, "favorite"), fb("a", 2, "favorite"),
        fb("b", 1, "favorite"), fb("b", 2, "favorite"),
    ]
    r = ItemCFRanker(all_fb)
    pref = UserPreference(destination="大理", tags=["海景"])
    listings = [listing(1), listing(2)]

    plain = recommend(pref, listings)
    boosted = recommend(pref, listings, ranker=r,
                        feedback=[fb("a", 1, "favorite")])
    assert len(boosted) == len(plain) == 2
    for item in boosted:
        assert 0.0 <= item.score <= 100.0
        assert item.reasons  # 可解释理由仍在
    # 规则分相同的前提下，注入模型层后至少一条分数发生变化
    assert any(p.score != b.score for p, b in zip(plain, boosted))
    assert blend(50.0, 0.5) == 0.75 * 50.0 + 25.0 * 0.5
