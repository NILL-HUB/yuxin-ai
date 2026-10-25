"""Neo4j 全文检索查询串清洗单测（2026-10-14 实测缺陷守卫）。

背景：`db.index.fulltext.queryNodes` 走 Lucene 语法，调用方传用户原文时，
`：`/`（）`/`/`/`1)` 等字符会让索引报 52U00「Could not parse the given fulltext
search query」——整条 BM25 召回静默返回空（记忆召回质量悄悄下降，无用户可见症状）。
"""

from internal.service.memory.fulltext_query import (
    sanitize_fulltext_phrase,
    sanitize_fulltext_query,
)


def test_punctuation_heavy_query_is_sanitized():
    raw = "继续执行（上一轮卡在迭代上限）。现在：1) 桌面客户端已在线，video_asset_clean / video_finish 都能用；2) 出片 1080x1920"
    cleaned = sanitize_fulltext_query(raw)
    for char in "：（）/;,)(":
        assert char not in cleaned
    assert "video_asset_clean" in cleaned
    assert "1080x1920" in cleaned
    assert "桌面客户端已在线" in cleaned


def test_lucene_metacharacters_are_dropped():
    cleaned = sanitize_fulltext_query('+抄经 -静心 && "佛歌" ~10 * 心? [a] {b} ^c')
    assert "+" not in cleaned and "-" not in cleaned
    assert "&&" not in cleaned and '"' not in cleaned
    assert "*" not in cleaned and "?" not in cleaned
    assert "抄经" in cleaned and "佛歌" in cleaned


def test_empty_or_symbol_only_query_returns_empty_string():
    assert sanitize_fulltext_query("") == ""
    assert sanitize_fulltext_query("（）：/，。！") == ""
    assert sanitize_fulltext_query(None) == ""


def test_terms_are_capped_to_avoid_huge_queries():
    raw = " ".join(f"词{i}" for i in range(200))
    cleaned = sanitize_fulltext_query(raw)
    assert len(cleaned.split()) == 24


def test_single_token_length_is_capped():
    cleaned = sanitize_fulltext_query("甲" * 200)
    assert len(cleaned) == 32


def test_phrase_query_keeps_terms_in_order():
    """短语查询：避免 Lucene 默认 OR 把共享单字的无关记忆拉进来。"""
    assert sanitize_fulltext_phrase("搜新闻（并）汇报三条") == '"搜新闻 并 汇报三条"'
    assert sanitize_fulltext_phrase("（）：/，。！") == ""
