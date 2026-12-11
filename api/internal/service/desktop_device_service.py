"""桌面设备注册与动态 bridge 解析服务。

链路：桌面端登录 → 上报 {device_id, bridge_origin, bridge_token} →
服务端加密存 desktop_device 表 → Agent 工具执行时按 account_id 动态解析
出该账号默认设备的 bridge 地址与 token，替代静态 DESKTOP_BRIDGE_* 配置。
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from injector import inject
from sqlalchemy.exc import IntegrityError

from internal.exception import NotFoundException, ValidateErrorException
from internal.model import DesktopDevice
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .tool_credential_encryptor import decrypt_value, encrypt_value

logger = logging.getLogger(__name__)

# 设备租约阈值：`last_seen_at` 超过该秒数即视为离线，不再参与 bridge 解析。
# 约束：必须显著大于桌面端心跳间隔（客户端 main.js 为 60s），以容忍网络抖动、
# 短时休眠，以及**服务端忙碌时心跳超时**（2026-10-13 实测：一次多代理出片任务期间
# API 线程繁忙，客户端心跳连续超时 → 3 个周期后设备被判离线 → 本机工具报
# 「未找到可用的桌面设备」，而客户端其实一直在线）。故取 5 个心跳周期。
# 判定为**读时计算**（见 _effective_status），不写库、不依赖后台任务。
DEVICE_ONLINE_TTL_SECONDS = 300

# 占位 bridge origin：手机 App（Capacitor）没有本地 HTTP 服务，云端无法直连，
# 只能经 Socket.IO 设备网关下发。这类设备仍需要一行 device 记录（在线判定、
# 默认设备、会话绑定都依赖它），但 `bridge_origin` 必须是形如 URL 的占位值。
#
# 单一权威：`is_gateway_origin()` 判定，`resolve_bridge` / `resolve_bridge_for`
# 遇到占位即返回 None → 调用方自动走网关通道（见 local_kb_storage_service）。
GATEWAY_BRIDGE_ORIGIN = "gateway://device"


def is_gateway_origin(origin: str | None) -> bool:
    """该 bridge origin 是否为「只走设备网关」的占位值（手机 App）。"""
    return str(origin or "").strip().lower().startswith("gateway://")


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_machine_key(*, name: str, platform: str, arch: str) -> str:
    """把上报的机器信息归一成物理机器身份（同机多安装形态归并键）。

    只取「换安装包不会变」的字段：主机名 + 平台 + 架构。
    **不含** device_id（随 userData 变）、client_version（随升级变）、
    os_version（系统升级会变）——这些一变就会把同一台机器拆成两台。
    三者全空时返回空串：宁可退化按 device_id 判，也不要造一个会误并所有空上报的键。
    """
    parts = [
        str(name or "").strip().lower(),
        str(platform or "").strip().lower(),
        str(arch or "").strip().lower(),
    ]
    if not any(parts):
        return ""
    return "|".join(parts)[:255]


@inject
class DesktopDeviceService(BaseService):
    """桌面设备注册：单账号多设备，按 account_id 解析默认设备 bridge。"""

    def __init__(self, db: SQLAlchemy = None):
        self.db = db

    def register(
        self,
        *,
        account_id: UUID,
        device_id: str,
        bridge_origin: str,
        bridge_token: str,
        name: str = "",
        platform: str = "",
        os_name: str = "",
        os_version: str = "",
        arch: str = "",
        client_version: str = "",
    ) -> dict:
        """注册/更新设备（同一 account_id + device_id 幂等 UPSERT）。"""
        device_id = str(device_id or "").strip()
        bridge_origin = str(bridge_origin or "").strip().rstrip("/")
        bridge_token = str(bridge_token or "").strip()
        if not device_id:
            raise ValidateErrorException("device_id 不能为空")
        if not bridge_origin:
            raise ValidateErrorException("bridge_origin 不能为空")
        # 手机 App（Capacitor）没有本地 HTTP 服务，注册时传占位 origin
        # `gateway://device`：这类设备只能经 Socket.IO 设备网关下发，
        # 云端不直连。除占位值外，其余仍必须是合法 http(s) 地址。
        if not is_gateway_origin(bridge_origin) and not bridge_origin.startswith(
            ("http://", "https://")
        ):
            raise ValidateErrorException("bridge_origin 必须以 http:// 或 https:// 开头")
        if not bridge_token:
            raise ValidateErrorException("bridge_token 不能为空")

        token_encrypted = encrypt_value(bridge_token)
        machine_key = normalize_machine_key(name=name, platform=platform, arch=arch)
        existing = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.device_id == device_id,
            )
            .one_or_none()
        )
        if existing is None:
            # 新设备接管默认：同账号旧设备一并取消默认。否则重装/换机后会出现
            # 多台「默认设备」（2026-11-19 实测同账号两条 is_default=true），
            # resolve_bridge 的优先级语义与「使用此设备」都会含糊。
            #
            # 同机换安装形态（生产版 ↔ Dev 版 userData 不同 → 新 device_id）是
            # **同一台机器**：它的旧行必须随新行一起收敛，否则设备列表出现
            # 「同名两台、版本一旧一新」，解绑旧的以后历史会话还会被判离线。
            # 旧行不删除（历史会话/schedule_task 仍按 device_id 归属），但标记
            # revoked 并让新行接管默认与在线心跳。
            if machine_key:
                siblings = (
                    self.db.session.query(DesktopDevice)
                    .filter(
                        DesktopDevice.account_id == account_id,
                        DesktopDevice.machine_key == machine_key,
                        DesktopDevice.device_id != device_id,
                    )
                    .all()
                )
                for sibling in siblings:
                    if sibling.status != "revoked":
                        sibling.status = "revoked"
                        sibling.is_default = False
                        logger.info(
                            "同机旧设备身份已收敛为解绑 account=%s old=%s new=%s machine=%s",
                            account_id,
                            sibling.device_id,
                            device_id,
                            machine_key,
                        )
            self.db.session.query(DesktopDevice).filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.is_default.is_(True),
            ).update({DesktopDevice.is_default: False}, synchronize_session=False)
            device = DesktopDevice(
                account_id=account_id,
                device_id=device_id,
                machine_key=machine_key,
                name=name or "",
                platform=platform or "",
                os_name=os_name or "",
                os_version=os_version or "",
                arch=arch or "",
                client_version=client_version or "",
                bridge_origin=bridge_origin,
                bridge_token_encrypted=token_encrypted,
                is_default=True,
                status="online",
                last_seen_at=_utcnow_naive(),
            )
            self.db.session.add(device)
            try:
                self.db.session.commit()
            except IntegrityError:
                # 并发注册竞态：客户端启动注册与 60s 心跳可能同时到达，双双查不到 existing
                # 后双双 INSERT，(account_id, device_id) 唯一约束冲突。
                # 历史缺陷：此处直接 500 → 客户端心跳持续失败 → 服务端 bridge token 永不刷新
                # → 本机工具调用全部 unauthorized（2026-10-07 实测「看桌面文件」整链失败）。
                # 处置：回滚后按更新路径收敛，保证 token 刷新这一关键副作用必然发生。
                self.db.session.rollback()
                existing = (
                    self.db.session.query(DesktopDevice)
                    .filter(
                        DesktopDevice.account_id == account_id,
                        DesktopDevice.device_id == device_id,
                    )
                    .one_or_none()
                )
                if existing is None:
                    raise
                was_online = existing.status == "online"
                self.update(
                    existing,
                    name=name or existing.name,
                    platform=platform or existing.platform,
                    machine_key=machine_key or existing.machine_key,
                    os_name=os_name or existing.os_name,
                    os_version=os_version or existing.os_version,
                    arch=arch or existing.arch,
                    client_version=client_version or existing.client_version,
                    bridge_origin=bridge_origin,
                    bridge_token_encrypted=token_encrypted,
                    status="online",
                    last_seen_at=_utcnow_naive(),
                )
                logger.info(
                    "桌面设备注册并发冲突已收敛为更新 account=%s device=%s", account_id, device_id
                )
                if not was_online:
                    self._emit_device_status(device_id, "online", name=existing.name)
                return self._to_dict(existing)
            logger.info("桌面设备注册成功 account=%s device=%s", account_id, device_id)
            self._emit_device_status(device_id, "online", name=device.name)
        else:
            # 心跳复用本接口（每 60s 一次）：只在状态发生「非在线 → 在线」跃迁时广播，
            # 避免 60s 一次的重复推送。
            was_online = existing.status == "online"
            self.update(
                existing,
                name=name or existing.name,
                platform=platform or existing.platform,
                machine_key=machine_key or existing.machine_key,
                os_name=os_name or existing.os_name,
                os_version=os_version or existing.os_version,
                arch=arch or existing.arch,
                client_version=client_version or existing.client_version,
                bridge_origin=bridge_origin,
                bridge_token_encrypted=token_encrypted,
                status="online",
                last_seen_at=_utcnow_naive(),
            )
            # 心跳复用本接口（桌面端定时重新注册刷新 last_seen_at），故更新路径降为
            # debug 避免刷屏；首次注册仍保留 info，保证「设备上线」可观测。
            logger.debug("桌面设备心跳/更新 account=%s device=%s", account_id, device_id)
            if not was_online:
                self._emit_device_status(device_id, "online", name=existing.name)

        return self._to_dict(existing if existing is not None else device)

    def resolve_bridge(self, account_id: UUID) -> tuple[str, str] | None:
        """解析该账号可用的 bridge (origin, token)；无可用设备返回 None。

        优先级：默认设备 > 最近活跃设备。要求 status=online **且心跳在租约内**
        （last_seen_at 距现在不超过 DEVICE_ONLINE_TTL_SECONDS）。设备关机或休眠后
        心跳中断，超过租约即不再返回，避免任务被派给已离线的设备。
        """
        lease_threshold = _utcnow_naive() - timedelta(seconds=DEVICE_ONLINE_TTL_SECONDS)
        device = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.status == "online",
                DesktopDevice.last_seen_at >= lease_threshold,
            )
            .order_by(DesktopDevice.is_default.desc(), DesktopDevice.last_seen_at.desc())
            .first()
        )
        if device is None:
            return None
        if not device.bridge_origin or not device.bridge_token_encrypted:
            return None
        # 手机 App：有设备记录但没有可直连的 HTTP 服务，交给设备网关通道
        if is_gateway_origin(device.bridge_origin):
            return None
        try:
            token = decrypt_value(device.bridge_token_encrypted)
        except ValueError:
            logger.warning("桌面设备 token 解密失败 device=%s", device.device_id)
            return None
        return str(device.bridge_origin).rstrip("/"), token

    def resolve_active_device(self, account_id: UUID) -> DesktopDevice | None:
        """解析该账号当前可用的设备行（与 resolve_bridge 同口径：默认设备 > 最近活跃，
        且心跳在租约内）。

        为什么单独暴露：**本地知识库**的文件只存在于某台电脑上，登记时必须知道
        "文件在哪台机器上"（`upload_file.device_id`）——只拿 origin/token 不足以表达归属。

        ExecutionTarget 注入时：cloud 直接返回 None（不猜设备），device 只解析目标设备。
        """
        from internal.core.agent.execution_target_context import (
            current_execution_target,
        )

        target = current_execution_target()
        lease_threshold = _utcnow_naive() - timedelta(seconds=DEVICE_ONLINE_TTL_SECONDS)
        query = self.db.session.query(DesktopDevice).filter(
            DesktopDevice.account_id == account_id,
            DesktopDevice.status == "online",
            DesktopDevice.last_seen_at >= lease_threshold,
        )
        if target is not None:
            if target.is_cloud:
                return None
            query = query.filter(DesktopDevice.device_id == target.device_id)
        device = (
            query.order_by(
                DesktopDevice.is_default.desc(), DesktopDevice.last_seen_at.desc()
            )
            .first()
        )
        if device is None and target is not None:
            # 设备目标绑定的是旧 device_id：同机新身份在线时回退，避免
            # 「会话在设备上、设备其实在线」却被判不可用。
            device = self._resolve_machine_sibling(
                account_id, target.device_id, lease_threshold
            )
        return device

    def resolve_bridge_for(self, account_id: UUID, device_id: str) -> tuple[str, str] | None:
        """解析**指定设备**的 bridge (origin, token)；不存在/非本人/离线返回 None。

        与 resolve_bridge 使用同一可用性判据（status=online 且心跳在租约内），
        保证「设备列表显示在线」与「指定设备能否执行」两处口径一致。

        **同机身份回退**：历史会话/定时任务绑定的是旧 device_id（换安装形态或重装
        前登记的）。那台物理机器现在以新 device_id 在线时，必须回退到同 machine_key
        的在线行——否则「设备列表显示在线、历史会话点进去说离线」自相矛盾
        （2026-12-03 实测 81 条会话误判）。回退**只允许同机**：绝不能落到另一台电脑。
        """
        device_id = str(device_id or "").strip()
        if not device_id:
            return None
        lease_threshold = _utcnow_naive() - timedelta(seconds=DEVICE_ONLINE_TTL_SECONDS)
        device = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.device_id == device_id,
                DesktopDevice.status == "online",
                DesktopDevice.last_seen_at >= lease_threshold,
            )
            .one_or_none()
        )
        if device is None:
            device = self._resolve_machine_sibling(account_id, device_id, lease_threshold)
        if device is None:
            return None
        if not device.bridge_origin or not device.bridge_token_encrypted:
            return None
        # 手机 App：有设备记录但没有可直连的 HTTP 服务，交给设备网关通道
        if is_gateway_origin(device.bridge_origin):
            return None
        try:
            token = decrypt_value(device.bridge_token_encrypted)
        except ValueError:
            logger.warning("指定设备 token 解密失败 device=%s", device_id)
            return None
        return str(device.bridge_origin).rstrip("/"), token

    def device_bindable(self, account_id: UUID, device_id: str) -> bool:
        """会话绑定前校验：设备属于该账号且未被解绑（**是否在线不阻断绑定**）。

        离线设备允许绑定：执行时由 resolver 返回「指定设备离线」的明确错误，
        用户无需因设备临时离线而重新选择。

        同机归并：旧 device_id 已解绑、但同一台机器以新身份在线时允许继续绑定
        （执行经 `_resolve_machine_sibling` 落到在线行），否则用户会看到
        「设备明明在线，却提示已解绑」。
        """
        device_id = str(device_id or "").strip()
        if not device_id:
            return False
        device = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.device_id == device_id,
            )
            .one_or_none()
        )
        if device is None:
            return False
        if device.status != "revoked":
            return True
        lease_threshold = _utcnow_naive() - timedelta(seconds=DEVICE_ONLINE_TTL_SECONDS)
        return self._resolve_machine_sibling(account_id, device_id, lease_threshold) is not None

    def list_devices(
        self, account_id: UUID, *, include_revoked: bool = False
    ) -> list[dict]:
        """列出该账号的设备（token 脱敏，不返回明文）。

        默认**不返回已解绑设备**：解绑是用户的删除动作，列表里再留着一条「已解绑 +
        解绑按钮」既无操作价值，也让「解绑了还在」看起来像 bug（2026-12-03 实测）。
        历史会话/定时任务仍按 device_id 归属，不受列表隐藏影响。
        `include_revoked=True` 仅供管理/排障显式查看。
        """
        query = self.db.session.query(DesktopDevice).filter(
            DesktopDevice.account_id == account_id
        )
        if not include_revoked:
            query = query.filter(DesktopDevice.status != "revoked")
        rows = query.order_by(DesktopDevice.created_at.desc()).all()
        return [self._to_dict(row) for row in rows]

    def _resolve_machine_sibling(
        self, account_id: UUID, device_id: str, lease_threshold: datetime
    ) -> DesktopDevice | None:
        """按物理机器身份找同机的在线行（旧 device_id → 当前有效身份）。

        判据必须严格：只在「这个 device_id 属于该账号」且「它的 machine_key 非空」时
        才回退，且回退目标必须是同账号、同 machine_key、在线且心跳在租约内。
        machine_key 为空的历史行**不回退**——那会把不同机器并到一起。
        """
        anchor = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.device_id == device_id,
            )
            .one_or_none()
        )
        machine_key = str(getattr(anchor, "machine_key", "") or "").strip()
        if not machine_key:
            return None
        sibling = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.machine_key == machine_key,
                DesktopDevice.device_id != device_id,
                DesktopDevice.status == "online",
                DesktopDevice.last_seen_at >= lease_threshold,
            )
            .order_by(DesktopDevice.is_default.desc(), DesktopDevice.last_seen_at.desc())
            .first()
        )
        if sibling is not None:
            logger.info(
                "设备解析回退到同机在线身份 account=%s requested=%s resolved=%s",
                account_id,
                device_id,
                sibling.device_id,
            )
        return sibling

    def revoke(self, account_id: UUID, device_id: str) -> bool:
        """吊销设备（置为 revoked，resolver 随即不再返回）。"""
        device = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.device_id == device_id,
            )
            .one_or_none()
        )
        if device is None:
            raise NotFoundException("设备不存在")
        self.update(device, status="revoked")
        self._emit_device_status(device.device_id, "revoked", name=device.name)
        return True

    def verify_bridge_token(self, device_id: str, token: str) -> bool:
        """校验设备身份：device_id + bridge_token（解密比对，常量时间）；吊销即失效。

        设备网关（/device 连接鉴权）与结果回传端点共用；凭证复用注册时上报的
        随机 bridge_token，不新增 token 类型——吊销设备即同时失去网关访问。
        """
        import hmac as _hmac

        device_id = str(device_id or "").strip()
        token = str(token or "").strip()
        if not device_id or not token:
            return False
        device = (
            self.db.session.query(DesktopDevice)
            .filter(DesktopDevice.device_id == device_id)
            .first()
        )
        if device is None or device.status == "revoked" or not device.bridge_token_encrypted:
            return False
        try:
            expected = decrypt_value(device.bridge_token_encrypted)
        except ValueError:
            logger.warning("设备 token 解密失败 device=%s", device_id)
            return False
        return _hmac.compare_digest(str(expected), token)

    @staticmethod
    def _emit_device_status(device_id: str, status: str, *, name: str = "") -> None:
        """向订阅了该设备的连接广播状态变更（设备列表实时刷新用）。

        Redis/通道不可用时静默降级——该通知不承载业务语义，失败不得影响
        注册/吊销主流程。仅在状态「跃迁」时调用（心跳不广播）。
        """
        try:
            from internal.lib.websocket_manager import ws_manager

            ws_manager.emit_to_device(
                device_id,
                {"device_id": device_id, "status": status, "name": name},
                event="device_status_changed",
            )
        except Exception:
            logger.debug("设备状态通知发送失败 device=%s status=%s", device_id, status, exc_info=True)

    def update_device(
        self,
        account_id: UUID,
        device_id: str,
        *,
        name: str | None = None,
        is_default: bool | None = None,
    ) -> dict:
        """更新设备展示名 / 默认标记（设备管理动作，仅限本人设备）。

        - name：去除首尾空白后写入；超长拒绝；空串表示清空展示名。
        - is_default=True：同账号其他设备一并置为非默认（互斥）；已解绑设备不允许设默认。
        - 两个字段都为 None 时拒绝，避免静默 no-op。
        """
        device_id = str(device_id or "").strip()
        if not device_id:
            raise ValidateErrorException("device_id 不能为空")
        if name is None and is_default is None:
            raise ValidateErrorException("缺少需要更新的字段（name / is_default）")

        device = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account_id,
                DesktopDevice.device_id == device_id,
            )
            .one_or_none()
        )
        if device is None:
            raise NotFoundException("设备不存在")

        updates: dict = {}
        if name is not None:
            normalized = str(name).strip()
            if len(normalized) > 128:
                raise ValidateErrorException("设备名称过长（最多 128 字符）")
            updates["name"] = normalized
        if is_default is not None:
            if is_default and device.status == "revoked":
                raise ValidateErrorException("已解绑的设备不能设为默认")
            updates["is_default"] = bool(is_default)

        if is_default:
            others = (
                self.db.session.query(DesktopDevice)
                .filter(
                    DesktopDevice.account_id == account_id,
                    DesktopDevice.device_id != device_id,
                    DesktopDevice.is_default.is_(True),
                )
                .all()
            )
            for other in others:
                self.update(other, is_default=False)

        self.update(device, **updates)
        return self._to_dict(device)

    @staticmethod
    def _effective_status(device: DesktopDevice) -> str:
        """读时计算的展示态：revoked/offline 原样返回；online 但心跳超租约则显示 offline。

        不写库：避免心跳中断时反复 UPDATE；同时保证展示态与 resolve_bridge 的可用性
        判定一致——否则界面显示「在线」、本机操作却解析不到设备。
        """
        if device.status != "online":
            return device.status
        last_seen = device.last_seen_at
        if last_seen is None:
            return "offline"
        if (_utcnow_naive() - last_seen).total_seconds() > DEVICE_ONLINE_TTL_SECONDS:
            return "offline"
        return "online"

    @staticmethod
    def _to_dict(device: DesktopDevice) -> dict:
        return {
            "device_id": device.device_id,
            "name": device.name,
            "platform": device.platform,
            "machine_key": getattr(device, "machine_key", "") or "",
            "os_name": device.os_name,
            "os_version": device.os_version,
            "arch": device.arch,
            "client_version": device.client_version,
            "bridge_origin": device.bridge_origin,
            "is_default": bool(device.is_default),
            "status": DesktopDeviceService._effective_status(device),
            "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
        }
