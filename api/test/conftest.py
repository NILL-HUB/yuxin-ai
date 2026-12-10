import os
from types import SimpleNamespace

import faulthandler
import signal

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.orm import sessionmaker

# Python 3.11 兼容：项目使用 from datetime import UTC（3.11+ 语法），
# 本地测试环境若为 3.10 则在导入项目模块前注入 UTC 别名。
import datetime as _dt
if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc

# 在导入应用前关闭外部 tracing，避免初始化阶段产生联网副作用。
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.pop("LANGCHAIN_API_KEY", None)
os.environ.pop("LANGSMITH_API_KEY", None)

# 测试默认连接本机 Docker 容器内的 PostgreSQL（docker-compose 将 5432 映射到 127.0.0.1），
# 与生产部署（docker）保持一致，真实模拟生产环境。可用环境变量覆盖（如 CI 使用独立实例）。
from pkg.env_loader import load_project_env  # noqa: E402

load_project_env()
if not os.getenv("POSTGRES_HOST"):
    os.environ["POSTGRES_HOST"] = "127.0.0.1"
if os.getenv("POSTGRES_HOST"):
    os.environ["SQLALCHEMY_DATABASE_URI"] = (
        f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}@"
        f"{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT', '5432')}/"
        f"{os.getenv('POSTGRES_DB')}?client_encoding=utf8"
    )


@pytest.fixture(autouse=True)
def _disable_external_tracing(monkeypatch):
    """关闭外部 tracing，上报链路会干扰离线测试且没有业务价值。"""
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    yield


@pytest.fixture(autouse=True)
def _reset_socketio_state():
    """每个测试都从干净的 Socket.IO 全局状态开始，避免模块级单例串扰。"""
    from internal.extension import socketio_extension

    socketio_extension.socketio = None
    yield
    socketio_extension.socketio = None


# 测试卡死定位（2026-11-14）：全量跑时偶发卡死（单文件跑 2 分钟全绿），
# `faulthandler` + SIGUSR1 可在卡住时 dump 所有线程栈：
#   kill -USR1 <pytest pid>  → stderr 输出每个线程的 Python 栈
try:
    faulthandler.register(signal.SIGUSR1, all_threads=True)
except Exception:  # pragma: no cover - 非 POSIX 平台
    pass


@pytest.fixture(autouse=True)
def _disable_memory_anchors(monkeypatch):
    """测试默认关闭记忆锚点生成（`AnchorConfig.enabled`）。

    为什么必须默认关（2026-11-12 实测）：三路并行改造后，锚点**生成**提前到
    写入之前（`MemoryWriteService._parallel_extract`），任何走 `_write_full` /
    `_write_summary` 的用例都会真的去打一次锚点 LLM（prompt 库查 DB + 模型调用），
    实测把 `test_memory_write_service_owner.py` 挂死 10 分钟以上。

    需要验证锚点的用例（`test_diary_anchors.py` / `test_write_parallel_extract.py`）
    自己替换 `MemoryAnchorService` 或显式把 `settings.anchor.enabled` 置回 True，
    不受本 fixture 影响。
    """
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.anchor, "enabled", False, raising=False)
    yield


@pytest.fixture(autouse=True)
def _stub_memory_write_dispatch(monkeypatch):
    """测试默认**不真派发**记忆写入任务。

    2026-11-12 收敛后三入口统一走 `MemoryWriteDispatcher` → Celery `memory` 队列。
    测试里不能真的 `.delay()`：broker 可用时会堆任务（被 worker 消费 → 打真实 LLM
    并写脏数据），broker 不可用时会走降级分支同步执行（同样是真实 LLM + 写库）。

    需要验证派发行为的用例（`test_memory_write_dispatcher.py`）会在用例内再次
    monkeypatch 同名属性，覆盖本替身。
    """
    from internal.task import memory_write_tasks as task_mod

    class _StubTask:
        def delay(self, **kwargs):
            return "test-task-id"

    monkeypatch.setattr(task_mod, "write_conversation_memory", _StubTask())
    monkeypatch.setattr(task_mod, "refresh_memory_digest", _StubTask())
    yield


@pytest.fixture(autouse=True)
def _allow_admin_rbac_in_tests(monkeypatch):
    """路由测试默认放行管理端 RBAC；专项鉴权测试可在用例内覆盖该替身。"""
    from app.http import support

    async def _fake_resolve_admin_permission(permission_code=None):
        return {
            "id": "00000000-0000-0000-0000-000000000000",
            "roles": ["super_admin"],
            "permissions": ["*"],
        }, None

    monkeypatch.setattr(support, "_resolve_admin_permission", _fake_resolve_admin_permission)
    yield


@pytest.fixture
def app():
    """返回 Flask 应用，并开启测试模式。"""
    from app.http.app import app as _app

    _app.config["TESTING"] = True
    # 测试阶段关闭鉴权，聚焦参数校验与 handler/service 逻辑。
    _app.config["LOGIN_DISABLED"] = True
    _app.config["WTF_CSRF_ENABLED"] = False
    return _app


_TEST_FERNET = Fernet(Fernet.generate_key())

_MODEL_POOL_CONFIG_DDL = """
CREATE TABLE resource_pool_config (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    provider VARCHAR(128) NOT NULL,
    model_name VARCHAR(255) NOT NULL,
    display_name VARCHAR(255) NOT NULL DEFAULT '',
    description VARCHAR(512) NOT NULL DEFAULT '',
    tier VARCHAR(64) NOT NULL DEFAULT 'standard',
    capabilities TEXT NOT NULL DEFAULT '[]',
    price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    input_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    output_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    input_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    output_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    price_per_call NUMERIC NOT NULL DEFAULT 0,
    cost_per_call NUMERIC NOT NULL DEFAULT 0,
    pricing_mode VARCHAR(16) NOT NULL DEFAULT 'token',
    billing_unit VARCHAR(32) NOT NULL DEFAULT 'call',
    peak_price_per_call NUMERIC NOT NULL DEFAULT 0,
    peak_cost_per_call NUMERIC NOT NULL DEFAULT 0,
    valley_price_per_call NUMERIC NOT NULL DEFAULT 0,
    valley_cost_per_call NUMERIC NOT NULL DEFAULT 0,
    peak_valley_enabled BOOLEAN NOT NULL DEFAULT 0,
    cache_pricing_enabled BOOLEAN NOT NULL DEFAULT 0,
    input_cached_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    input_cached_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_input_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_output_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_input_cached_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_input_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_output_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_input_cached_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    valley_input_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    valley_output_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    valley_input_cached_price_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    valley_input_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    valley_output_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    valley_input_cached_cost_per_1k_tokens NUMERIC NOT NULL DEFAULT 0,
    peak_windows TEXT NOT NULL DEFAULT '[]',
    max_input_tokens INTEGER NOT NULL DEFAULT 0,
    max_output_tokens INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(64) NOT NULL DEFAULT 'active',
    model_type VARCHAR(32) NOT NULL DEFAULT 'chat',
    scope VARCHAR(16) NOT NULL DEFAULT 'platform',
    account_id VARCHAR(36),
    resource_config TEXT NOT NULL DEFAULT '{}',
    compatible_api VARCHAR(32) NOT NULL DEFAULT 'openai',
    fallback_model_id VARCHAR(36),
    priority INTEGER NOT NULL DEFAULT 0,
    embedding_dimension INTEGER,
    updated_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL
)
"""

_MODEL_KEY_CONFIG_DDL = """
CREATE TABLE model_key_config (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    provider VARCHAR(128) NOT NULL,
    key_alias VARCHAR(255) NOT NULL,
    key_value_encrypted TEXT NOT NULL DEFAULT '',
    resource_kind VARCHAR(32) NOT NULL DEFAULT 'chat',
    credential_schema TEXT NOT NULL DEFAULT '[]',
    credentials_encrypted TEXT NOT NULL DEFAULT '{}',
    tenant_quota NUMERIC NOT NULL DEFAULT 0,
    status VARCHAR(64) NOT NULL DEFAULT 'active',
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_used_at DATETIME,
    circuit_opened_at DATETIME,
    effective_at DATETIME,
    expires_at DATETIME,
    used_credits NUMERIC NOT NULL DEFAULT 0,
    model_id VARCHAR(36),
    updated_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL
)
"""

_API_TOOL_PROVIDER_DDL = """
CREATE TABLE api_tool_provider (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    account_id VARCHAR(36),
    created_by_admin VARCHAR(36),
    name VARCHAR(255) NOT NULL DEFAULT '',
    icon VARCHAR(255) NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    openapi_schema TEXT NOT NULL DEFAULT '',
    headers TEXT NOT NULL DEFAULT '[]',
    resource_id VARCHAR(36),
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

# 2026-12-10：搜索端点迁入 API 工具域（api_tool.engine='search'），
# 搜索相关测试需要这两张表（内存 SQLite）。
_API_TOOL_DDL = """
CREATE TABLE api_tool (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    account_id VARCHAR(36),
    provider_id VARCHAR(36) NOT NULL,
    name VARCHAR(255) NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    url VARCHAR(255) NOT NULL DEFAULT '',
    method VARCHAR(255) NOT NULL DEFAULT '',
    parameters TEXT NOT NULL DEFAULT '[]',
    output_schema TEXT NOT NULL DEFAULT '{}',
    task_keywords TEXT NOT NULL DEFAULT '[]',
    engine VARCHAR(32) NOT NULL DEFAULT 'http',
    adapter_key VARCHAR(64) NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    enabled BOOLEAN NOT NULL DEFAULT 1,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

# api_tool_provider.account 是 lazy="joined"：任何 provider 查询都会 JOIN account 表，
# 内存 SQLite 下必须建这张最小表，否则报 "no such table: account"。
_ACCOUNT_MINIMAL_DDL = """
CREATE TABLE account (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    name VARCHAR(255) NOT NULL DEFAULT '',
    user_no VARCHAR(255) NOT NULL DEFAULT '',
    username VARCHAR(255) NOT NULL DEFAULT '',
    email VARCHAR(255) NOT NULL DEFAULT '',
    email_verified_at DATETIME,
    phone VARCHAR(255) NOT NULL DEFAULT '',
    phone_verified_at DATETIME,
    sms_notify_enabled BOOLEAN NOT NULL DEFAULT 0,
    avatar VARCHAR(255) NOT NULL DEFAULT '',
    password VARCHAR(255) NOT NULL DEFAULT '',
    password_salt VARCHAR(255) NOT NULL DEFAULT '',
    password_version INTEGER NOT NULL DEFAULT 1,
    password_changed_at DATETIME,
    status VARCHAR(64) NOT NULL DEFAULT 'active',
    disabled_at DATETIME,
    disabled_by VARCHAR(36),
    disabled_reason VARCHAR(1024) NOT NULL DEFAULT '',
    deleted_at DATETIME,
    deleted_by VARCHAR(36),
    deleted_reason VARCHAR(1024) NOT NULL DEFAULT '',
    assistant_agent_conversation_id VARCHAR(36),
    last_login_at DATETIME,
    last_login_ip VARCHAR(255) NOT NULL DEFAULT '',
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

_MODEL_PROVIDER_CONFIG_DDL = """
CREATE TABLE model_provider_config (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    name VARCHAR(128) NOT NULL,    label VARCHAR(255) NOT NULL DEFAULT '',
    description TEXT,
    icon VARCHAR(512),
    background VARCHAR(32) NOT NULL DEFAULT '#FFFFFF',
    default_base_url VARCHAR(512) NOT NULL,
    supported_model_types TEXT NOT NULL DEFAULT '["chat"]',
    extra_headers TEXT NOT NULL DEFAULT '{}',
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    updated_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL
)
"""

_MODEL_TIER_POLICY_DDL = """
CREATE TABLE model_tier_policy (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    tier_code VARCHAR(64) NOT NULL,
    tier_name VARCHAR(128) NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    allowed_models TEXT NOT NULL DEFAULT '[]',
    default_model VARCHAR(255) NOT NULL DEFAULT '',
    updated_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL
)
"""

_BILLING_USAGE_EVENT_DDL = """
CREATE TABLE billing_usage_event (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    task_id VARCHAR(128) NOT NULL DEFAULT '',
    model_id VARCHAR(64),
    account_id VARCHAR(36),
    resource_id VARCHAR(64),
    resource_kind VARCHAR(32) NOT NULL DEFAULT '',
    tool_name VARCHAR(128) NOT NULL DEFAULT '',
    source_type VARCHAR(64) NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    price_tier VARCHAR(16) NOT NULL DEFAULT '',
    moment DATETIME,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    quantity INTEGER NOT NULL DEFAULT 0,
    unit VARCHAR(32) NOT NULL DEFAULT '',
    billing_basis VARCHAR(64) NOT NULL DEFAULT '',
    is_estimated BOOLEAN NOT NULL DEFAULT FALSE,
    estimated_credits INTEGER NOT NULL DEFAULT 0,
    actual_credits INTEGER NOT NULL DEFAULT 0,
    cost_credits INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL
)
"""

_BILLING_RECONCILIATION_DDL = """
CREATE TABLE billing_reconciliation (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    task_id VARCHAR(128) NOT NULL UNIQUE,
    account_id VARCHAR(36) NOT NULL,
    estimated_credits INTEGER NOT NULL DEFAULT 0,
    actual_credits INTEGER NOT NULL DEFAULT 0,
    diff_credits INTEGER NOT NULL DEFAULT 0,
    cost_credits INTEGER NOT NULL DEFAULT 0,
    cost_amount NUMERIC NOT NULL DEFAULT 0,
    status VARCHAR(32) NOT NULL DEFAULT 'settled',
    alert_flags TEXT NOT NULL DEFAULT '[]',
    settled_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL
)
"""


@pytest.fixture
def model_pool_db(monkeypatch):
    """真实内存 SQLite 会话 + 模型池表，并在运行期间注入稳定的 Fernet 密钥。"""
    from internal.service import admin_model_pool_service as svc

    monkeypatch.setattr(svc, "_FERNET", _TEST_FERNET)

    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql(_MODEL_POOL_CONFIG_DDL)
        conn.exec_driver_sql(_MODEL_KEY_CONFIG_DDL)
        conn.exec_driver_sql(_ACCOUNT_MINIMAL_DDL)
        conn.exec_driver_sql(_API_TOOL_PROVIDER_DDL)
        conn.exec_driver_sql(_API_TOOL_DDL)
        conn.exec_driver_sql(_MODEL_PROVIDER_CONFIG_DDL)
        conn.exec_driver_sql(_MODEL_TIER_POLICY_DDL)
        conn.exec_driver_sql(_BILLING_USAGE_EVENT_DDL)
        conn.exec_driver_sql(_BILLING_RECONCILIATION_DDL)
        conn.commit()

    session_factory = sessionmaker(bind=engine, autoflush=False)
    session = session_factory()
    db_shim = SimpleNamespace(session=session, engine=engine)
    try:
        yield db_shim
    finally:
        session.close()
        engine.dispose()
