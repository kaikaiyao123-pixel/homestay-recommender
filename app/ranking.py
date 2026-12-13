"""模型层抽象：可插拔排序器接口与特征向量。

设计目标：
- 规则推荐（recommender.py）保持独立、零依赖、可离线运行；
- 模型层通过 Ranker 协议注入，不改动 API 与前端；
- 默认无模型层时行为与纯规则版完全一致。
"""

from typing import Protocol

from app.models import Feedback, Listing, UserPreference
from app.recommender import ScoreBreakdown


class Ranker(Protocol):
    """排序器协议：对单个候选房源给出 0-1 的模型分。

    实现方只需满足 score() 签名即可注入 recommend()，无需继承。
    name 用于 API 响应标注实际使用的模型层。
    """

    name: str

    def score(
        self,
        listing: Listing,
        pref: UserPreference,
        feedback: list[Feedback],
        base: ScoreBreakdown,
    ) -> float:
        """返回 0-1 的模型分（越高越匹配）。"""
        ...


def feature_vector(base: ScoreBreakdown, listing: Listing) -> list[float]:
    """把规则打分明细与房源属性拼成特征向量。

    顺序固定，作为 GBDT 等模型的输入；维度稳定是测试断言的一部分。
    """
    return [
        base.destination,
        base.tags,
        base.price,
        base.rating,
        base.guests,
        base.feedback,
        float(listing.price_per_night),
        listing.rating,
        float(listing.max_guests),
        float(len(listing.tags)),
    ]


FEATURE_NAMES = [
    "destination", "tags", "price", "rating", "guests", "feedback",
    "price_per_night", "listing_rating", "max_guests", "tag_count",
]

# 模型分与规则分的融合权重：规则分占 75%，模型分（0-1）映射到 0-25。
RULE_WEIGHT = 0.75
MODEL_WEIGHT = 25.0


def blend(rule_total: float, model_score: float) -> float:
    """将 0-100 的规则分与 0-1 的模型分融合并裁剪到 0-100。"""
    return max(0.0, min(100.0, RULE_WEIGHT * rule_total + MODEL_WEIGHT * model_score))
