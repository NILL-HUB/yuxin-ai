"""Neo4j 全文检索（Lucene）查询串清洗：**唯一入口**。

**为什么需要**：`db.index.fulltext.queryNodes()` 走 Lucene 查询语法，而调用方传的是
**用户原文**——其中的 `：`/`（）`/`/`/`?`/`-`/`*` 等会被当作查询语法。实测（2026-10-14）：
一条含「1)」「：」「/」的长中文需求直接让索引报
`52U00: Could not parse the given fulltext search query`，**整条 BM25 召回静默失败**
（`_tkg_recall` 只打一行 warning 就返回空 → 记忆召回质量悄悄下降，无用户可见症状）。

做法：把任意文本切成「词元」（字母/数字/汉字/下划线序列），丢弃纯符号，按空格连接
（Lucene 默认 OR），并限制词元数量——索引侧与查询侧由同一分析器分词，因此**保留
中文连续串**（不额外切分）即可命中。
"""

from __future__ import annotations

import re

# Lucene 保留字符（Neo4j 全文索引沿用 Lucene 语法）：
#   + - && || ! ( ) { } [ ] ^ " ~ * ? : \ /
# 这里不逐字符转义，而是**按词元重建**查询串——转义容易漏、且对中文无意义。
_TOKEN_RE = re.compile(r"[0-9A-Za-z_\u4e00-\u9fff]+")

# 词元上限：超长查询会显著拖慢索引（用户粘贴整段需求时尤其明显），截断无实质损失。
_MAX_TERMS = 24
# 单个词元长度上限：防止粘贴无空白的超长串把查询变成一条巨型 term。
_MAX_TERM_LENGTH = 32


def sanitize_fulltext_query(text: str, *, max_terms: int = _MAX_TERMS) -> str:
    """把任意用户文本清洗成可被 Lucene 解析的查询串；无有效词元时返回空串。

    调用方必须在空串时**跳过该检索分支**（空查询同样会报解析错误）。
    """
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(str(text or "")):
        token = match.group(0)[:_MAX_TERM_LENGTH]
        if token:
            tokens.append(token)
        if len(tokens) >= max_terms:
            break
    return " ".join(tokens)


def sanitize_fulltext_phrase(text: str, *, max_terms: int = _MAX_TERMS) -> str:
    """把用户原文清洗成 Lucene **短语查询**；无有效词元时返回空串。

    Lucene 默认用 OR 连接分词后的 term，而 Neo4j 的 CJK 分析器会把中文切成
    单字/双字；一条「搜新闻并汇报三条」会因此命中所有含「新/闻/报/三」等
    单字的无关记忆（2026-10-24 实测：视频草稿偏好被排到新闻查询第 1）。
    短语查询要求这些 term 按原顺序连续出现，既保留精确命中，又不再把
    「碰巧共享单字」的条目拉进来。向量召回仍负责语义兜底。
    """
    cleaned = sanitize_fulltext_query(text, max_terms=max_terms)
    if not cleaned:
        return ""
    # 清洗后的串只含字母/数字/汉字/下划线/空格，不会带入 Lucene 元字符。
    return f'"{cleaned}"'


__all__ = ["sanitize_fulltext_query", "sanitize_fulltext_phrase"]
