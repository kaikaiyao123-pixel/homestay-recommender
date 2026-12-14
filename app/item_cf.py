"""ItemCF 协同过滤模型层：零新依赖，纯标准库实现。

思路：
- 从跨用户反馈构建 user→item 评分表，用余弦相似度衡量物品间相似；
- 对当前用户交互过的房源，按相似度加权得到候选房源的模型分；
- 无反馈 / 无共同用户时回退到中性分 0.5，保证冷启动可用。
"""

from collections import defaultdict
from math import sqrt, tanh

from app.models import Feedback, Listing, UserPreference
from app.recommender import ScoreBreakdown

# 行为强度：收藏为正，跳过为弱负，不喜欢为强负
ACTION_VALUE = {"favorite": 1.0, "skip": -0.2, "dislike": -1.0}
NEUTRAL_SCORE = 0.5  # 冷启动回退分


class ItemCFRanker:
    """基于物品的协同过滤排序器，遵循 Ranker 协议。"""

    name = "item_cf"

    def __init__(self, all_feedback: list[Feedback] | None = None):
        self.user_items: dict[str, dict[int, float]] = defaultdict(dict)
        self.item_users: dict[int, dict[str, float]] = defaultdict(dict)
        self._sim_cache: dict[tuple[int, int], float] = {}
        for fb in all_feedback or []:
            self._add(fb)

    @classmethod
    def build(cls, all_feedback: list[Feedback]) -> "ItemCFRanker":
        return cls(all_feedback)

    def _add(self, fb: Feedback) -> None:
        value = ACTION_VALUE.get(fb.action)
        if value is None:
            return
        # 同一用户+房源以最新反馈为准（数据库已保证唯一，这里对内存构造再兜底）
        self.user_items[fb.client_id][fb.listing_id] = value
        self.item_users[fb.listing_id][fb.client_id] = value
        self._sim_cache.clear()

    def similarity(self, item_a: int, item_b: int) -> float:
        """两个物品的余弦相似度，基于共同评分用户；无共同用户返回 0。"""
        if item_a == item_b:
            return 1.0
        key = (min(item_a, item_b), max(item_a, item_b))
        if key in self._sim_cache:
            return self._sim_cache[key]
        users_a = self.item_users.get(item_a, {})
        users_b = self.item_users.get(item_b, {})
        common = set(users_a) & set(users_b)
        if not common:
            self._sim_cache[key] = 0.0
            return 0.0
        dot = sum(users_a[u] * users_b[u] for u in common)
        norm_a = sqrt(sum(v * v for v in users_a.values()))
        norm_b = sqrt(sum(v * v for v in users_b.values()))
        sim = dot / (norm_a * norm_b) if norm_a and norm_b else 0.0
        self._sim_cache[key] = sim
        return sim

    def score(
        self,
        listing: Listing,
        pref: UserPreference,
        feedback: list[Feedback],
        base: ScoreBreakdown,
    ) -> float:
        """返回 0-1 的模型分。当前用户反馈由调用方按 client_id 过滤后传入。"""
        # 当前用户交互过的房源 → 评分
        user_ratings: dict[int, float] = {}
        for fb in feedback:
            value = ACTION_VALUE.get(fb.action)
            if value is not None:
                user_ratings[fb.listing_id] = value
        if not user_ratings:
            return NEUTRAL_SCORE  # 冷启动：用户无历史

        weighted = 0.0
        sim_sum = 0.0
        for item_id, rating in user_ratings.items():
            sim = self.similarity(listing.id, item_id)
            if sim == 0.0:
                continue
            weighted += sim * rating
            sim_sum += abs(sim)
        if sim_sum == 0.0:
            return NEUTRAL_SCORE  # 冷启动：候选与历史无相似性

        # tanh 压缩到 (-1,1)，再线性映射到 (0,1)
        return (tanh(weighted / sim_sum) + 1.0) / 2.0
