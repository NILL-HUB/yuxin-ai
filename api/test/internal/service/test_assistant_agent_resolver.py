"""助手应用 id 解析器的回归测试（2026-10-12 幽灵 app 根治）。

锁定三件事：
1. **DB 名称解析是权威**：命中「小钰」应用时优先于 env；
2. **env 兜底必须指向真实存在的应用**：指向空气（幽灵 id）时视为解析失败，
   而不是返回一个谁都连不上的 UUID —— 这是本次缺陷能潜伏至今的关键；
3. `try_` 安全版在失败时返回 None（展示类逻辑不阻断主流程）。
"""
from uuid import UUID, uuid4

import pytest

from internal.exception import NotFoundException
from internal.service.assistant_agent_resolver import (
    resolve_assistant_agent_app_id,
    try_resolve_assistant_agent_app_id,
)
from test.context import TestApp


class _StubQuery:
    """按调用顺序依次返回预设结果（模拟 名称查询 → 存在性校验 两次查询）。"""

    def __init__(self, results: list):
        self._results = results

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._results.pop(0) if self._results else None


class _StubDB:
    """db 替身：`session.query(...).first()` 按预设顺序依次返回结果。

    解析器会查两次（先按名称、再校验 env id 是否存在），故用共享列表按序消费。
    """

    def __init__(self, results: list):
        self._results = list(results)
        self.session = self

    def query(self, _model):
        return _StubQuery(self._results)


def _db(*results):
    return _StubDB(list(results))


def _app(app_id):
    return type("_App", (), {"id": app_id, "name": "小钰"})()


def _with_config(app_id_value):
    app = TestApp(__name__)
    app.config["ASSISTANT_AGENT_ID"] = app_id_value
    return app


class TestResolveByDbName:
    def test_db_name_hit_wins_over_env(self):
        """DB 命中「小钰」时，即使 env 配了别的值也以 DB 为准（权威解析键）。"""
        db_id = uuid4()
        env_id = uuid4()
        app = _with_config(str(env_id))

        with app.app_context():
            resolved = resolve_assistant_agent_app_id(_db(_app(db_id)))

        assert resolved == db_id

    def test_falls_back_to_env_when_db_misses_and_app_exists(self):
        """DB 未命中但 env 指向**真实存在**的应用 → 采用 env（首启兜底语义）。"""
        env_id = uuid4()
        app = _with_config(str(env_id))

        with app.app_context():
            resolved = resolve_assistant_agent_app_id(_db(None, _app(env_id)))

        assert resolved == env_id


class TestGhostAppIsRejected:
    def test_env_pointing_to_missing_app_is_rejected(self):
        """★ 回归锁：env 指向不存在的应用（幽灵 id）必须解析失败。

        历史行为是直接返回该 UUID，于是每次定时任务执行都把悬空 id 写进
        `conversation.app_id`（会话列表 `app_name` 恒空），且 4 处直读 env 的
        代码各自拿到同一个空气值 —— 极难自查。
        """
        app = _with_config(str(uuid4()))

        with app.app_context():
            with pytest.raises(NotFoundException):
                resolve_assistant_agent_app_id(_db(None, None))

    def test_placeholder_env_is_rejected(self):
        """env 仍是 .env.example 占位符时视为未配置。"""
        app = _with_config("your-assistant-agent-id")

        with app.app_context():
            with pytest.raises(NotFoundException):
                resolve_assistant_agent_app_id(_db(None))

    def test_invalid_uuid_env_is_rejected(self):
        app = _with_config("not-a-uuid")

        with app.app_context():
            with pytest.raises(NotFoundException):
                resolve_assistant_agent_app_id(_db(None))

    def test_missing_env_entirely_is_rejected(self):
        app = TestApp(__name__)

        with app.app_context():
            with pytest.raises(NotFoundException):
                resolve_assistant_agent_app_id(_db(None))


class TestTryResolve:
    def test_returns_id_on_success(self):
        db_id = uuid4()

        with TestApp(__name__).app_context():
            assert try_resolve_assistant_agent_app_id(_db(_app(db_id))) == db_id

    def test_returns_none_on_failure(self):
        """安全版失败返回 None —— 展示类逻辑不得因解析失败而中断。"""
        app = _with_config(str(uuid4()))

        with app.app_context():
            assert try_resolve_assistant_agent_app_id(_db(None, None)) is None


class TestNoDbIsPermissive:
    def test_without_db_env_is_trusted(self):
        """无 db（测试替身 / 无 app context）时无法校验，按历史语义信任 env。

        校验的目的是挡住"生产环境指向空气"，而不是让缺 db 的调用方失败。
        """
        env_id = uuid4()
        app = _with_config(str(env_id))

        with app.app_context():
            assert resolve_assistant_agent_app_id(None) == env_id
