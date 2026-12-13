"""模型层抽象接口测试：Ranker 协议、特征向量、融合函数。"""

from app.models import Listing, UserPreference
from app.ranking import FEATURE_NAMES, blend, feature_vector
from app.recommender import recommend, score_listing


def mk_listing() -> Listing:
    return Listing(
        id=1, title="测试房源", location="大理·才村", price_per_night=400,
        rating=4.7, tags=["海景", "文艺"], max_guests=3, bedrooms=2,
    )


class FixedRanker:
    """固定返回指定模型分的假排序器，用于验证融合逻辑。"""

    name = "fixed"
    score_calls = 0

    def __init__(self, value: float):
        self.value = value

    def score(self, listing, pref, feedback, base) -> float:
        type(self).score_calls += 1
        return self.value


def test_feature_vector_shape_stable():
    listing = mk_listing()
    pref = UserPreference(destination="大理", tags=["海景"], budget_max=500)
    base = score_listing(listing, pref)
    vec = feature_vector(base, listing)
    assert len(vec) == len(FEATURE_NAMES) == 10
    assert all(isinstance(v, float) for v in vec)


def test_blend_ranges():
    assert blend(100.0, 1.0) == 100.0        # 满分不越界
    assert blend(0.0, 0.0) == 0.0
    assert 0.0 <= blend(60.0, 0.5) <= 100.0
    assert blend(0.0, 1.0) == 25.0           # 模型分映射为 0-25


def test_no_ranker_keeps_pure_rule_behavior():
    """默认无模型层时，分数必须等于纯规则分——保证向后兼容。"""
    listing = mk_listing()
    pref = UserPreference(destination="大理", tags=["海景"], budget_max=500)
    rule_score = score_listing(listing, pref).total
    results = recommend(pref, [listing], ranker=None)
    assert results[0].score == rule_score


def test_ranker_inject_changes_score():
    listing = mk_listing()
    pref = UserPreference(destination="大理", tags=["海景"], budget_max=500)
    rule_score = score_listing(listing, pref).total

    FixedRanker.score_calls = 0
    boosted = recommend(pref, [listing], ranker=FixedRanker(1.0))[0]
    assert boosted.score > rule_score       # 模型给满分时应提升
    assert FixedRanker.score_calls == 1

    lowered = recommend(pref, [listing], ranker=FixedRanker(0.0))[0]
    assert lowered.score <= rule_score      # 模型给零分时不高于规则分


def test_ranker_does_not_change_reasons():
    """模型层只调分，不破坏规则理由的可解释性。"""
    listing = mk_listing()
    pref = UserPreference(destination="大理", tags=["海景"], budget_max=500)
    plain = recommend(pref, [listing])[0]
    with_model = recommend(pref, [listing], ranker=FixedRanker(0.9))[0]
    assert plain.reasons == with_model.reasons
