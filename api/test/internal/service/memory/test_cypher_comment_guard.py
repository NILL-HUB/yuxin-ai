"""Cypher 注释守卫：Cypher 只认 `//`，用 `#` 会让整条查询语法错误。

历史缺陷：`profile_graph.sync_from_explicit_episodes` 的查询里写了 `# 机密记忆…`
作为行注释，Neo4j 直接抛 CypherSyntaxError —— 而调用点 try/except 只记一条 warning，
于是「画像库从显式 Episode 同步」**长期静默失效**（traits/preferences 恒为 0，
排障时只看到一行不显眼的警告）。本用例把这类错误挡在提交前。
"""
import re
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[4]  # api/（test/internal/service/memory → api）
_RUN_PATTERN = re.compile(r'(session|tx)\.run\(\s*f?"""(.*?)"""', re.S)


def _iter_cypher_bodies():
    for path in (API_ROOT / "internal").rglob("*.py"):
        if "test" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:  # pragma: no cover - 读取失败与用例目标无关
            continue
        for match in _RUN_PATTERN.finditer(text):
            yield path, text[: match.start(2)].count("\n"), match.group(2)


def test_cypher_queries_do_not_use_hash_comments():
    offenders = []
    for path, base_line, body in _iter_cypher_bodies():
        for offset, line in enumerate(body.split("\n"), start=1):
            if line.strip().startswith("#"):
                offenders.append(f"{path.relative_to(API_ROOT)}:{base_line + offset}: {line.strip()[:60]}")
    assert offenders == [], "Cypher 查询里不能使用 # 注释（应改为 //）：\n" + "\n".join(offenders)


def test_guard_actually_scans_cypher_bodies():
    """守卫自身有效性：仓库里必须能扫到 Cypher 查询体（否则守卫形同虚设）。"""
    assert len(list(_iter_cypher_bodies())) > 0
