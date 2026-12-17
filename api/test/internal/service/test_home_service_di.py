"""回归守卫：带 @inject 的 HomeService 必须能被 Injector 正常构造。

`HomeService.agent_subset_builder` 曾注解为 `typing.Any`；injector 处理
@inject dataclass 时会对 `Any` 字段抛 `TypeError: Injecting Any is not supported`，
导致首页 `/home/intent` 接口 500。这里用最小绑定复现依赖注入解析过程。
"""

from types import SimpleNamespace

from injector import Binder, Injector, Module

from internal.service.home_service import HomeService


class _HomeServiceModule(Module):
    def configure(self, binder: Binder) -> None:
        from internal.service.agent_pool_service import CrossPoolAgentSubsetBuilder
        from internal.service.intent_recognition_service import (
            IntentRecognitionService,
        )
        from internal.service.language_model_service import LanguageModelService
        from pkg.sqlalchemy import SQLAlchemy

        binder.bind(SQLAlchemy, to=SimpleNamespace(session=None))
        binder.bind(IntentRecognitionService, to=SimpleNamespace())
        binder.bind(LanguageModelService, to=SimpleNamespace())
        binder.bind(CrossPoolAgentSubsetBuilder, to=SimpleNamespace(tag="builder"))


def test_home_service_is_resolvable_by_injector():
    service = Injector([_HomeServiceModule()]).get(HomeService)

    assert service.agent_subset_builder.tag == "builder"
