"""Redis 客户端初始化（全仓唯一连接入口）。

瞬时故障韧性：Docker 部署下容器 DNS 偶发 ``Temporary failure in name
resolution`` / 连接被拒（实测 2026-11-21：一次 DNS 抖动让对话 run 的
``append_frame`` 连续失败 176 次，事件永久丢失、前端只能等到 idle 超时）。
对话事件日志与 run 状态都是「写丢即不可恢复」的数据，因此连接池统一带
指数退避重试（5 次，约 1.5s 覆盖短抖动），而不是在各调用点各写一套重试。
"""
import redis
from redis.backoff import ExponentialBackoff
from redis.connection import Connection, SSLConnection
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from redis.retry import Retry

# redis客户端
redis_client = redis.Redis()


def init_app(app) -> None:
    """初始化redis客户端"""
    # 1.检测不同的场景使用不同的连接方式
    connection_class = Connection
    if app.config.get("REDIS_USE_SSL", False):
        connection_class = SSLConnection

    # 2.创建redis连接池
    redis_client.connection_pool = redis.ConnectionPool(**{
        "host": app.config.get("REDIS_HOST", "localhost"),
        "port": app.config.get("REDIS_PORT", 6379),
        "username": app.config.get("REDIS_USERNAME", None),
        "password": app.config.get("REDIS_PASSWORD", None),
        "db": app.config.get("REDIS_DB", 0),
        "encoding": "utf-8",
        "decode_responses": False,
        "socket_connect_timeout": app.config.get("REDIS_SOCKET_CONNECT_TIMEOUT", 5),
        "socket_timeout": app.config.get("REDIS_SOCKET_TIMEOUT", 5),
        "health_check_interval": app.config.get("REDIS_HEALTH_CHECK_INTERVAL", 30),
        # 兼容不支持 HELLO 命令的旧版 Redis（本地/部分部署环境）
        "protocol": 2,
        # 瞬时网络/DNS 抖动重试（见模块 docstring）：0.05/0.1/0.2/0.4/0.8s
        "retry": Retry(ExponentialBackoff(cap=1.0, base=0.05), retries=5),
        "retry_on_error": [RedisConnectionError, RedisTimeoutError],
    }, connection_class=connection_class)

    app.extensions["redis"] = redis_client
