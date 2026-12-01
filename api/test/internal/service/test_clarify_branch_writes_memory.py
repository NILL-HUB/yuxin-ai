"""澄清/拒绝分支也必须写记忆（2026-12-02 生产实测缺陷）。

## 缺陷

`reject_or_confirm` 分支（指挥官判「需澄清/拒绝」）此前**直接 return，
完全不写记忆**。但用户的陈述是真实的：

```
用户：「我徒弟小李刚来半年」
指挥官：判 reject_or_confirm（需澄清「你想让我做什么」）
回答：「想让我帮你们做点什么呢？」
记忆：❌ 完全没有 → 这条事实永久丢失
```

并发 12 条实测：2–3 条走这条路径，全部丢失。

## 修法

在 `_stream_reject_or_confirm` 之后、`return` 之前补 `_write_memory_from_conversation`：
- query 用用户原话（会被正常提炼成 identity/relationship 等）；
- answer 用澄清问题（或占位文本），避免空回答触发写入守卫跳过。
"""
import ast
import inspect


class TestClarifyBranchWritesMemory:
    def test_reject_branch_calls_write_memory(self):
        from internal.service import assistant_agent_service as mod

        src = inspect.getsource(mod)
        # reject_or_confirm 调用点之后必须有记忆写入
        idx = src.index("yield from self._stream_reject_or_confirm(")
        # 找该分支的 return（限定在后 3000 字符内）
        window = src[idx: idx + 3000]
        assert "_write_memory_from_conversation" in window, (
            "reject_or_confirm 分支必须写记忆——否则用户陈述永久丢失"
        )

    def test_write_happens_before_return(self):
        from internal.service import assistant_agent_service as mod

        src = inspect.getsource(mod)
        idx = src.index("yield from self._stream_reject_or_confirm(")
        window = src[idx: idx + 3000]
        write_idx = window.index("_write_memory_from_conversation")
        return_idx = window.index("                return\n")
        assert write_idx < return_idx, "写入必须在 return 之前"

    def test_guards_empty_query(self):
        """空 query 不写入（避免无意义任务）。

        回归守卫：首版误用了 `stopped`——它是 `_stream_*` 系列的**局部变量**，
        在 `chat()` 作用域不存在，运行时 `NameError` 导致写入恒失败
        （生产实测：日志打出「澄清分支写记忆失败」+ NameError 堆栈）。
        """
        from internal.service import assistant_agent_service as mod

        src = inspect.getsource(mod)
        idx = src.index("yield from self._stream_reject_or_confirm(")
        window = src[idx: idx + 3000]
        assert 'str(req.query.data or "").strip()' in window

    def test_does_not_use_stopped_in_chat_scope(self):
        """不得在 `chat()` 作用域引用 `stopped`（该变量只在 _stream_* 内部）。"""
        from internal.service import assistant_agent_service as mod

        src = inspect.getsource(mod)
        idx = src.index("yield from self._stream_reject_or_confirm(")
        window = src[idx: idx + 3000]
        assert "if not stopped" not in window, (
            "`stopped` 在 chat() 作用域未定义，会导致 NameError"
        )

    def test_failure_is_silent(self):
        """写入失败不能阻断对话。"""
        from internal.service import assistant_agent_service as mod

        src = inspect.getsource(mod)
        idx = src.index("yield from self._stream_reject_or_confirm(")
        window = src[idx: idx + 3000]
        assert "不阻断对话" in window
