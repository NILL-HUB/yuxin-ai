import logging
from dataclasses import dataclass
from uuid import UUID

from injector import inject

from internal.entity.app_entity import AppStatus
from internal.exception import NotFoundException, ForbiddenException, FailException
from internal.lib.helper import generate_random_string
from internal.model import App, Account
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .icon_generator_service import IconGeneratorService


logger = logging.getLogger(__name__)


@inject
@dataclass
class AppIconService(BaseService):
    # `db` 必须显式声明为 dataclass 字段：injector 只按字段注解构造，而
    # `BaseService.db` 仅是**类注解**（不是字段），不声明就不会被注入 ⇒
    # `self.db` / `self.get()` / `self.update()` 抛 AttributeError。
    # 历史缺陷（2026-10-12 实测）：`POST /admin/apps/<id>/published-config/
    # regenerate-web-app-token` 与 `POST .../regenerate-icon` 均 500
    # （`'AppIconService' object has no attribute 'db'`）。
    db: SQLAlchemy
    icon_generator_service: IconGeneratorService

    def regenerate_web_app_token(self, app_id: UUID, account: Account) -> str:
        """根据传递的应用id+账号重新生成WebApp凭证标识"""
        return self._regenerate_web_app_token(self.get_app(app_id, account))

    def regenerate_web_app_token_for_admin(self, app_id: UUID) -> str:
        """管理员视角重新生成凭证（不校验归属，平台级应用同样可用）

        平台级应用（account_id 为空）没有归属账号，`get_app_owner_account_for_admin`
        会直接拒绝，因此必须由这里走无归属校验的加载路径。
        """
        app = self.get(App, app_id)
        if not app:
            raise NotFoundException("该应用不存在，请核实后重试")
        return self._regenerate_web_app_token(app)

    def _regenerate_web_app_token(self, app: App) -> str:
        """凭证重生成的唯一实现（用户入口与管理端入口共用）"""
        if app.status != AppStatus.PUBLISHED.value:
            raise FailException("应用未发布 无法生成WebApp凭证标识")

        token = generate_random_string(16)
        self.update(app, token=token)

        return token

    def regenerate_icon(self, app_id: UUID, account: Account) -> str:
        """根据传递的应用id重新生成应用图标"""
        app = self.get_app(app_id, account)

        try:
            logging.info(f"重新生成应用图标: app_id={app_id}, name={app.name}")
            icon_url = self.icon_generator_service.generate_icon(
                name=app.name,
                description=app.description or ""
            )
            logging.info(f"重新生成图标成功: {icon_url}")
        except Exception as e:
            logging.error(f"重新生成图标失败: {str(e)}")
            raise

        self.update(app, icon=icon_url)

        return icon_url

    def generate_icon_preview(self, name: str, description: str) -> str:
        """生成图标预览（不保存到应用）"""
        try:
            logging.info(f"生成图标预览: name={name}")
            icon_url = self.icon_generator_service.generate_icon(
                name=name,
                description=description or ""
            )
            logging.info(f"生成图标预览成功: {icon_url}")
            return icon_url
        except Exception as e:
            logging.error(f"生成图标预览失败: {str(e)}")
            raise

    def _generate_default_icon(self, app_name: str) -> str:
        """
        生成默认图标占位值

        Args:
            app_name: 应用名称

        Returns:
            str: 空字符串占位符（app.icon 列为 VARCHAR(255)，无法容纳 data URI）
        """
        # app.icon 列为 VARCHAR(255)，base64 SVG data URI 会超长导致写入失败
        # 返回空字符串占位，前端可基于应用名首字母渲染默认图标
        return ""

    def get_app(self, app_id: UUID, account: Account) -> App:
        """根据传递的id获取应用的基础信息"""
        app = self.get(App, app_id)

        if not app:
            raise NotFoundException("该应用不存在，请核实后重试")

        if app.account_id != account.id:
            raise ForbiddenException("当前账号无权限访问该应用，请核实后尝试")

        return app
