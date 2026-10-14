"""发布草稿服务单测（成片 → 待发布内容 → 状态机）。

用户语义（2026-10-14）：「未发布成品默认存本机草稿，可预览/改进，审批后发布」。
本文件覆盖草稿的校验、可反复修改、状态流转与脱敏输出。
"""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import NotFoundException, ValidateErrorException
from internal.service.platform_draft_service import PlatformDraftService


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = all_result

    def filter(self, *_a, **_k):
        return self

    def order_by(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return self._all_result or []


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []
        self.deleted = []

    def query(self, *_a, **_k):
        return self._queries.pop(0) if self._queries else _QueryStub()

    def add(self, value):
        self.added.append(value)

    def delete(self, value):
        self.deleted.append(value)

    def commit(self):
        pass


class _DBStub:
    def __init__(self, session):
        self.session = session

    @contextmanager
    def auto_commit(self):
        yield self.session


def _service(session):
    return PlatformDraftService(db=_DBStub(session))


def test_create_draft_normalizes_topics_and_requires_artifact():
    session = _SessionStub()
    service = _service(session)

    with pytest.raises(ValidateErrorException, match="必须关联成片"):
        service.save_draft(account_id=uuid4(), platform="xhs", title="只有标题")

    draft = service.save_draft(
        account_id=uuid4(),
        platform="xhs",
        local_path=r"D:\drafts\a.mp4",
        title="抄经静心",
        caption="一笔一画",
        topics=["#抄经", " 静心 ", "抄经"],
    )

    assert draft["status"] == "draft"
    assert draft["topics"] == ["抄经", "静心"]  # 去 # 去重
    assert draft["local_path"].endswith("a.mp4")
    assert session.added[0].topics == ["抄经", "静心"]


def test_topics_over_limit_rejected_not_truncated():
    with pytest.raises(ValidateErrorException, match="话题过多"):
        _service(_SessionStub()).save_draft(
            account_id=uuid4(), platform="xhs", local_path="p",
            topics=[f"t{i}" for i in range(11)],
        )


def test_update_draft_returns_to_draft_status():
    """「让小钰改进」= 改内容 → 状态回到待发布（已发布过的不算已发布）。"""
    row = SimpleNamespace(
        id=uuid4(), platform="xhs", document_id=None, local_path="p", device_id="",
        title="旧标题", caption="旧正文", topics=["旧"], cover_document_id=None,
        status="published", published_url="https://x", last_error="", published_at=None,
        created_at=None, owner_account_id=uuid4(),
    )
    session = _SessionStub([_QueryStub(one_or_none_result=row)])
    draft = _service(session).save_draft(
        account_id=row.owner_account_id, platform="xhs", draft_id=row.id, title="新标题"
    )

    assert row.title == "新标题"
    assert row.caption == "旧正文"  # 未给的字段保持
    assert row.status == "draft"
    assert draft["status"] == "draft"


def test_mark_published_and_failed_keep_readable_state():
    row = SimpleNamespace(
        id=uuid4(), platform="xhs", document_id=None, local_path="p", device_id="",
        title="t", caption="c", topics=[], cover_document_id=None,
        status="draft", published_url="", last_error="", published_at=None, created_at=None,
    )
    # 每次状态变更都会重新查行（服务内部 _get_owned_row）→ 每次调用各给一个 stub
    service = _service(
        _SessionStub([_QueryStub(one_or_none_result=row), _QueryStub(one_or_none_result=row)])
    )
    published = service.mark_published(account_id=uuid4(), draft_id=row.id, published_url="https://xhs/1")
    assert published["status"] == "published"
    assert published["published_url"] == "https://xhs/1"
    assert published["published_at"] is not None

    failed = service.mark_failed(account_id=uuid4(), draft_id=row.id, reason="风控拦截")
    assert failed["status"] == "failed"
    assert "风控拦截" in failed["last_error"]


def test_missing_draft_is_not_found():
    with pytest.raises(NotFoundException):
        _service(_SessionStub([_QueryStub(one_or_none_result=None)])).get_draft(
            account_id=uuid4(), draft_id=uuid4()
        )


def test_unknown_platform_rejected():
    with pytest.raises(ValidateErrorException, match="不支持的平台"):
        _service(_SessionStub()).save_draft(account_id=uuid4(), platform="weibo", local_path="p")
