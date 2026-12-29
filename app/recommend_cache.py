"""推荐排序结果的进程内有界缓存（LRU + TTL）。

设计要点（对应性能优化建议「对语义检索结果/排序分做缓存」）：
- 只缓存 recommend() 的排序结果（静态 listing 字段 + 分数 / reasons / breakdown），
  不缓存实时余量与封面——这两项由调用方在缓存命中后仍逐次注入，保证库存实时准确；
- 缓存键包含 preference / limit / semantic / client_id / feedback 指纹，
  任一用户反馈变化即自动失效，无需显式清理；
- TTL 兜底保证后台改房源或种子变动后最终一致；有界 LRU 防止内存无界增长；
- 多 worker 下每个进程独立持有缓存（纯函数结果，无跨进程一致性要求）。

说明：语义排序 SemanticRanker().fit() 与规则打分都被缓存跳过，
这是原 1.8s 基线（语义模式）的主要优化来源。
"""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict

from app.models import Feedback, UserPreference

DEFAULT_TTL_SECONDS = 60.0
DEFAULT_MAX_ENTRIES = 256


class RecommendCache:
    """线程安全的有界 LRU + TTL 缓存，存取均深拷贝避免调用方就地修改污染缓存。"""

    def __init__(self, ttl: float = DEFAULT_TTL_SECONDS, max_entries: int = DEFAULT_MAX_ENTRIES):
        self.ttl = ttl
        self.max_entries = max_entries
        self._data: OrderedDict[tuple, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def make_key(
        pref: UserPreference,
        limit: int,
        semantic: bool,
        client_id: str,
        feedback: list[Feedback],
    ) -> tuple:
        """构造稳定缓存键；feedback 以排序后的不可变指纹纳入，变更即失效。"""
        fb = tuple(sorted((f.listing_id, f.action, f.reason or "") for f in feedback))
        return (
            pref.destination.strip(),
            pref.budget_min,
            pref.budget_max,
            pref.guests,
            tuple(sorted(pref.tags)),
            limit,
            bool(semantic),
            client_id,
            fb,
        )

    def get(self, key: tuple):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, value = entry
            if time.monotonic() > expires_at:
                del self._data[key]
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return copy.deepcopy(value)

    def set(self, key: tuple, value) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self.ttl, copy.deepcopy(value))
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def clear(self) -> None:
        """清空缓存并重置命中计数（数据变更或测试隔离时调用）。"""
        with self._lock:
            self._data.clear()
            self.hits = 0
            self.misses = 0

    def stats(self) -> dict:
        with self._lock:
            return {
                "size": len(self._data),
                "hits": self.hits,
                "misses": self.misses,
                "ttl": self.ttl,
                "max_entries": self.max_entries,
            }


CACHE = RecommendCache()
