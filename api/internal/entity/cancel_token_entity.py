import threading
import time
from typing import Callable

# 外部停止源（如 Redis 停止标记）的最小检查间隔（秒）。
# LLM 流式节点会逐 chunk 调 is_cancelled；不节流会把 Redis 打成 QPS 热点。
DEFAULT_EXTERNAL_CHECK_INTERVAL = 0.5


class CancelToken:
    """本轮执行的停止令牌。

    ``external_check`` 用于跨进程停止：对话已任务化，Celery 进程执行 Agent，
    而「停止」请求落在 API 进程；只靠内存 Event 永远取消不到 Celery 里的
    执行线程。传入一个读共享状态（Redis 停止标记）的回调后，Agent 的 LLM
    流、工具循环与执行器循环都能在阈值内感知并收口。
    """

    def __init__(
        self,
        external_check: Callable[[], bool] | None = None,
        *,
        external_check_interval: float = DEFAULT_EXTERNAL_CHECK_INTERVAL,
    ) -> None:
        self._event = threading.Event()
        self._external_check = external_check
        self._external_check_interval = max(0.0, float(external_check_interval))
        self._last_external_check = 0.0
        # 多线程（LLM 流 / 工具看门狗 / 执行器循环）并发检查时只让一个线程
        # 访问外部源，避免同一个 0.5s 窗口内重复打 Redis。
        self._external_lock = threading.Lock()

    def is_cancelled(self) -> bool:
        if self._event.is_set():
            return True
        if self._external_check is None:
            return False
        now = time.monotonic()
        if now - self._last_external_check < self._external_check_interval:
            return False
        if not self._external_lock.acquire(blocking=False):
            return False
        try:
            # 先记录检查时间：外部源异常时也按同一间隔重试，避免每个 chunk 都打一次。
            self._last_external_check = now
            if self._external_check():
                self._event.set()
                return True
            return False
        except Exception:
            # 停止检查是尽力而为：外部源不可用时不能反过来打断正常生成。
            return False
        finally:
            self._external_lock.release()

    def cancel(self) -> None:
        self._event.set()

    def reset(self) -> None:
        self._event.clear()
        self._last_external_check = 0.0
