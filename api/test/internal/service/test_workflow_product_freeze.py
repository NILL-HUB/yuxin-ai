"""工作流应用类型冻结（产品面），工作流仅作为组件。"""

from types import SimpleNamespace

import pytest

from internal.exception import FailException
from internal.service.app_service import AppService, _import_app_type


def _service():
    return AppService.__new__(AppService)


def test_publish_workflow_app_is_rejected():
    app = SimpleNamespace(id="app-1", app_type="workflow")

    with pytest.raises(FailException):
        _service()._publish_app_draft(app, {}, share_to_square=False)


def test_import_workflow_app_is_rejected():
    with pytest.raises(FailException):
        _import_app_type({"app_type": "workflow"})


def test_import_chatbot_app_passes():
    assert _import_app_type({"app_type": "chatbot"}) == "chatbot"
    assert _import_app_type({}) == "chatbot"
