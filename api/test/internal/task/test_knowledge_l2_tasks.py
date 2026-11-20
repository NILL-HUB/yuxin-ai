"""L2 按需解析任务测试。

L2 目标：让素材「能被精细修改」——由 L1 命中帧定位时间窗口，只在窗口内
按 0.5 秒/帧密抽并逐帧详述（不重扫全片）。
窗口内新帧**新建 Segment**（`metadata.tier2_window=True`），与 L1 粗抽帧区分。
"""
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[3]
CELERY_APP = API_ROOT / "app/http/celery_app.py"
TASK_FILE = API_ROOT / "internal/task/knowledge_l2_tasks.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class TestKnowledgeL2TaskRegistration:
    def test_task_module_exists(self):
        assert TASK_FILE.is_file(), "缺少 L2 解析任务模块"

    def test_task_module_registered_in_celery(self):
        """只靠 include 在部分 celery 版本下惰性加载不可靠，必须进 TASK_MODULES。"""
        source = _read(CELERY_APP)
        assert "knowledge_l2_tasks" in source, "任务模块必须登记进 TASK_MODULES"

    def test_task_module_explicitly_imported(self):
        """仅靠 include 在部分 celery 版本下惰性加载不可靠，须有显式 import 语句。"""
        source = _read(CELERY_APP)
        assert "internal.task.knowledge_l2_tasks as" in source

    def test_task_uses_shared_task_with_explicit_name(self):
        source = _read(TASK_FILE)
        assert "@shared_task" in source
        assert "internal.task.knowledge_l2_tasks." in source

    def test_task_is_retryable(self):
        source = _read(TASK_FILE)
        assert "max_retries" in source
        assert "self.retry" in source

    def test_task_fetches_service_from_injector(self):
        """任务内不得直接构造服务，须经 injector 拿依赖。"""
        source = _read(TASK_FILE)
        assert "injector" in source


class TestKnowledgeIndexingL2:
    def test_build_document_l2_exists(self):
        from internal.service.knowledge_indexing_service import KnowledgeIndexingService

        assert hasattr(KnowledgeIndexingService, "build_document_l2")


class TestL2StaleReap:
    """L2 消息丢失兜底：beat 巡检把超时 running 收敛为 error。"""

    def test_reap_task_registered_in_beat(self):
        source = _read(CELERY_APP)
        assert "reap_stale_l2_runs" in source
        assert "knowledge-l2-stale-reap" in source

    def test_reap_task_defined_with_name(self):
        source = _read(TASK_FILE)
        assert "internal.task.knowledge_l2_tasks.reap_stale_l2_runs" in source

    def test_build_task_uses_acks_late(self):
        """消息必须执行完才 ack：worker 重启不得静默丢任务。"""
        source = _read(TASK_FILE)
        assert "acks_late=True" in source
        assert "reject_on_worker_lost=True" in source

    def test_reap_respects_stale_threshold(self):
        """巡检必须按 started_at 判断，不能把正在跑的任务误杀。"""
        from internal.task import knowledge_l2_tasks

        assert hasattr(knowledge_l2_tasks, "reap_stale_l2_runs")
        source = _read(TASK_FILE)
        assert "stale_minutes" in source
        assert "_parse_l2_started_at" in source
