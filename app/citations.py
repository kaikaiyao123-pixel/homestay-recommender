"""房源引用标记的生成与校验（RAG P1）。

回答里用 ``[房源{id}]`` 标记引用房源，前端可点击跳详情。
安全约束（见 docs/RAG_P1_DESIGN.md）：
- id 只能来自工具观察结果，模型/片段编造的 id 必须剥离；
- 标记解析不碰用户内容拼接，前端用 DOM 节点渲染；
- 全部纯函数、零依赖、确定性，便于单测与反向注入。
"""

from __future__ import annotations

import re

# 语义意图判定词（RAG P1）：氛围/感受类描述词，命中且无明确目的地时触发语义检索。
# 收敛为"氛围/感受类"，避免"推荐大理的湖景房"这类精确查询误触发。
# 放在中立模块，避免 app.agent 与 app.chat 互相导入造成循环依赖。
SEMANTIC_HINTS: tuple[str, ...] = (
    "安静", "能看星星", "看星星", "星空", "氛围", "感觉", "设计感", "温馨", "治愈",
    "私密", "放松", "文艺", "有情调", "有特色", "不一样的", "特别的", "想找", "想住",
    "样的", "氛围感", "出片", "网红", "小众", "隐秘", "cozy", "静谧",
)


def wants_semantic(message: str, has_destination: bool = False) -> bool:
    """语义意图判定（纯函数）：无明确目的地 + 含描述性偏好词才触发。

    - has_destination=True（或消息含 DESTINATIONS）→ 走精确检索，避免语义拉进异地房源；
    - 仅当命中氛围/感受类描述词时才走语义检索。
    """
    if not message:
        return False
    from app.seed import DESTINATIONS
    if has_destination or any(d in message for d in DESTINATIONS):
        return False
    return any(hint.strip() in message for hint in SEMANTIC_HINTS)


# 引用标记：中文方括号，内部仅数字 id。限定长度防止超长串。
_CITATION_RE = re.compile(r"\[房源(\d{1,9})\]")


def extract_citation_ids(text: str) -> list[int]:
    """提取文本里所有 [房源id] 的数字 id（去重、保序）。"""
    if not text:
        return []
    seen: set[int] = set()
    out: list[int] = []
    for match in _CITATION_RE.finditer(str(text)):
        value = int(match.group(1))
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def sanitize_citations(text: str, allowed_ids: set[int] | list[int]) -> str:
    """剥离不在 allowed_ids 内的 [房源id] 标记，保留其余文本原样。

    注意：只处理合法的 ``[房源数字]`` 形式；形如 ``[房源abc]`` 的文本不是
    有效标记，原样保留（它是普通文本，不是 id 引用）。
    """
    if not text:
        return ""
    allowed = set(allowed_ids) if not isinstance(allowed_ids, set) else allowed_ids

    def repl(match: re.Match[str]) -> str:
        value = int(match.group(1))
        return match.group(0) if value in allowed else ""

    return _CITATION_RE.sub(repl, str(text))


def build_citation(listing_id: int) -> str:
    """生成一个房源引用标记。"""
    return f"[房源{int(listing_id)}]"


def cited_lines(items: list[dict], template: str | None = None) -> list[str]:
    """把语义检索结果渲染成带引用的行。

    template 支持 ``{citation}`` / ``{title}`` / ``{location}`` / ``{price}`` /
    ``{rooms}`` / ``{snippet}`` 占位符；默认模板简洁可读。
    """
    fmt = template or "{citation} {title}（{location}，¥{price}/晚，剩余 {rooms} 间）"
    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        lid = item.get("id")
        if not isinstance(lid, int) or isinstance(lid, bool):
            continue
        try:
            lines.append(
                fmt.format(
                    citation=build_citation(lid),
                    title=item.get("title", ""),
                    location=item.get("location", ""),
                    price=item.get("price_per_night", item.get("price", "")),
                    rooms=item.get("available_rooms", ""),
                    snippet=item.get("snippet", ""),
                )
            )
        except (KeyError, IndexError):
            continue
    return lines
