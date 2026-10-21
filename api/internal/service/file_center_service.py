"""用户文件中心服务：虚拟目录树的读取与组织操作。

只做「组织层」：物理对象归 RuntimeStorageProxy，删除/恢复归 RecycleBinService。
"""
import logging
from dataclasses import dataclass, field

from injector import inject

from internal.core.ports.storage_port import ObjectStoragePort
from internal.exception import NotFoundException, ValidateErrorException
from internal.extension.database_extension import db
from internal.model import FileCenterEntry, UploadFile
from internal.service.file_center_paths import ensure_path
from internal.service.recycle_bin_service import RecycleBinService
from internal.service.storage_quota_service import StorageQuotaService

logger = logging.getLogger(__name__)

_MAX_NAME_LEN = 512

# 可在右侧「文件」面板直接编辑的文本扩展名（与前端 FilePreviewPanel 的 TEXT_EXT 同源；
# 后端二次校验是安全边界，不依赖前端按钮显隐）
_TEXT_EDIT_EXTS = {
    "txt", "md", "markdown", "json", "csv", "log", "yaml", "yml", "xml",
    "html", "htm", "js", "ts", "py", "java", "go", "sql", "sh", "css",
}


@inject
@dataclass
class FileCenterService:
    """文件中心虚拟目录树服务。"""

    recycle_bin_service: RecycleBinService = field(default=None)
    storage: ObjectStoragePort = field(default=None)
    # 编辑产生的新版本/中间版本清理需要释放配额（与知识库同一服务）
    storage_quota_service: StorageQuotaService = field(default=None)

    # ------------------------------------------------------------------ #
    #  读取
    # ------------------------------------------------------------------ #
    def list_children(self, account_id, parent_id=None) -> list[FileCenterEntry]:
        """列出某目录下的直接子节点；parent_id 为 None 时列账号根。"""
        query = db.session.query(FileCenterEntry).filter(
            FileCenterEntry.account_id == account_id
        )
        if parent_id is None:
            query = query.filter(FileCenterEntry.parent_id.is_(None))
        else:
            query = query.filter(FileCenterEntry.parent_id == parent_id)
        return query.order_by(
            FileCenterEntry.is_folder.desc(), FileCenterEntry.name.asc()
        ).all()

    def list_children_view(self, account_id, parent_id=None) -> list[dict]:
        """列目录（面向接口/前端）：在节点字段上补充文件可访问 URL。

        `list_children` 保留纯 ORM 语义供 Agent 工具使用；本方法供 HTTP 层使用。
        """
        entries = self.list_children(account_id, parent_id=parent_id)
        info_map = self._file_info_map(e.upload_file_id for e in entries)
        items = []
        for e in entries:
            info = info_map.get(str(e.upload_file_id)) if e.upload_file_id else None
            items.append(
                {
                    "id": e.id,
                    "parent_id": e.parent_id,
                    "name": e.name,
                    "is_folder": bool(e.is_folder),
                    "upload_file_id": e.upload_file_id,
                    "source": e.source,
                    "origin": e.origin,
                    "url": (info or {}).get("url"),
                    "size": (info or {}).get("size"),
                    "created_at": e.created_at,
                }
            )
        return items

    def list_all_files(self, *, account_id, page: int = 1, page_size: int = 20) -> dict:
        """「全部文件」视图：账号下已入树的文件节点（分页）。"""
        import math

        page = max(int(page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = db.session.query(FileCenterEntry).filter(
            FileCenterEntry.account_id == account_id,
            FileCenterEntry.is_folder.is_(False),
        )
        total = query.count()
        rows = (
            query.order_by(FileCenterEntry.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        info_map = self._file_info_map(row.upload_file_id for row in rows)
        items = []
        for row in rows:
            info = info_map.get(str(row.upload_file_id)) if row.upload_file_id else None
            items.append(
                {
                    "entry_id": str(row.id),
                    "upload_file_id": str(row.upload_file_id) if row.upload_file_id else None,
                    "name": row.name,
                    "source": row.source,
                    "origin": row.origin,
                    "organized": True,
                    "url": (info or {}).get("url"),
                    "size": (info or {}).get("size"),
                    "created_at": row.created_at,
                }
            )
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": math.ceil(total / page_size) if total else 0,
            "total_record": total,
        }

    # ------------------------------------------------------------------ #
    #  组织操作
    # ------------------------------------------------------------------ #
    def mkdir(self, account_id, *, parent_id=None, name: str) -> FileCenterEntry:
        """在 parent_id 下新建目录。"""
        name = self._validate_name(name)
        if parent_id is not None:
            self._get_owned_entry(account_id, parent_id, expect_folder=True)
        self._assert_no_conflict(account_id, parent_id, name)
        entry = FileCenterEntry(
            account_id=account_id,
            parent_id=parent_id,
            name=name,
            is_folder=True,
            source="upload",
        )
        db.session.add(entry)
        db.session.commit()
        return entry

    def rename(self, account_id, entry_id, new_name: str) -> FileCenterEntry:
        """重命名节点（只改展示名，不动物理对象）。"""
        entry = self._get_owned_entry(account_id, entry_id)
        new_name = self._validate_name(new_name)
        if new_name == entry.name:
            return entry
        self._assert_no_conflict(account_id, entry.parent_id, new_name, exclude_id=entry.id)
        entry.name = new_name
        db.session.commit()
        return entry

    def move(self, account_id, entry_id, new_parent_id) -> FileCenterEntry:
        """把节点移动到 new_parent_id 目录下（禁止移动到自身子孙）。"""
        entry = self._get_owned_entry(account_id, entry_id)
        target_parent_id = None if new_parent_id in (None, "") else new_parent_id
        if target_parent_id is not None:
            self._get_owned_entry(account_id, target_parent_id, expect_folder=True)
            self._assert_not_cycle(entry, target_parent_id)
        self._assert_no_conflict(account_id, target_parent_id, entry.name, exclude_id=entry.id)
        entry.parent_id = target_parent_id
        db.session.commit()
        return entry

    def import_upload_file(
        self,
        account_id,
        *,
        upload_file_id,
        parent_id=None,
        name: str,
        source: str = "upload",
        origin: str | None = None,
    ) -> FileCenterEntry:
        """把一个 UploadFile 挂到指定目录下（已存在则直接返回其节点）。"""
        if parent_id is not None:
            self._get_owned_entry(account_id, parent_id, expect_folder=True)
        existing = (
            db.session.query(FileCenterEntry)
            .filter(
                FileCenterEntry.account_id == account_id,
                FileCenterEntry.upload_file_id == upload_file_id,
            )
            .one_or_none()
        )
        if existing is not None:
            return existing
        name = self._validate_name(name)
        self._assert_no_conflict(account_id, parent_id, name)
        entry = FileCenterEntry(
            account_id=account_id,
            parent_id=parent_id,
            name=name,
            is_folder=False,
            upload_file_id=upload_file_id,
            source=source,
            origin=origin,
        )
        db.session.add(entry)
        db.session.commit()
        return entry

    def delete_node(
        self,
        account_id,
        entry_id,
        *,
        deleted_by_type: str = "user",
        retention_days: int | None = None,
    ) -> None:
        """删除节点：文件节点 → 底层 upload_file 入回收站；目录节点 → 递归。"""
        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder:
            file_entries = self._collect_descendant_file_entries(account_id, entry.id)
            folder_ids = [entry.id] + [
                e.id for e in self._collect_descendant_folder_entries(account_id, entry.id)
            ]
            for file_entry in file_entries:
                self._recycle_file(account_id, file_entry, deleted_by_type, retention_days)
            db.session.query(FileCenterEntry).filter(
                FileCenterEntry.id.in_(folder_ids)
            ).delete(synchronize_session=False)
            db.session.commit()
        else:
            self._recycle_file(account_id, entry, deleted_by_type, retention_days)
            db.session.query(FileCenterEntry).filter(
                FileCenterEntry.id == entry.id
            ).delete(synchronize_session=False)
            db.session.commit()

    # ------------------------------------------------------------------ #
    #  文件内容（读 / 存）
    # ------------------------------------------------------------------ #
    def read_file(self, account_id, entry_id, *, limit: int = 0) -> dict:
        """读取文件节点对应的文本内容（UTF-8 尽力解码；超长按 limit 截断行数）。"""
        import os
        import tempfile

        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder or not entry.upload_file_id:
            raise ValidateErrorException("不是可读取的文件")
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        upload_file = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == entry.upload_file_id)
            .one_or_none()
        )
        if upload_file is None:
            raise NotFoundException("文件不存在")
        fd, tmp_path = tempfile.mkstemp()
        os.close(fd)
        try:
            self.storage.download_file(upload_file.key, tmp_path)
            with open(tmp_path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if limit and limit > 0:
            text = "\n".join(text.splitlines()[:limit])
        return {"ok": True, "name": upload_file.name, "content": text}

    def read_file_bytes(self, account_id, entry_id) -> dict:
        """读取文件节点内容（工具/内部用）：返回 name / extension / 当前版本 / 原始字节。"""
        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder or not entry.upload_file_id:
            raise ValidateErrorException("不是可读取的文件")
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        upload_file = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == entry.upload_file_id)
            .one_or_none()
        )
        if upload_file is None:
            raise NotFoundException("文件不存在")
        return {
            "name": upload_file.name,
            "extension": (getattr(upload_file, "extension", "") or "").strip().lower(),
            "upload_file_id": str(upload_file.id),
            "content": self._read_upload_file_bytes(upload_file),
        }

    def resolve_file_access(self, account_id, entry_id) -> dict:
        """解析文件节点的访问信息（**不下载内容**）：name / extension / 当前版本 / 公网 URL。

        与 `read_file_bytes` 的分工：视频素材等大文件交给外部 API（如百炼）直接抓取时，
        只需要可访问 URL，不应把整个文件读进内存。
        """
        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder or not entry.upload_file_id:
            raise ValidateErrorException("不是可访问的文件")
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        upload_file = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == entry.upload_file_id)
            .one_or_none()
        )
        if upload_file is None:
            raise NotFoundException("文件不存在")
        return {
            "name": upload_file.name,
            "extension": (getattr(upload_file, "extension", "") or "").strip().lower(),
            "upload_file_id": str(upload_file.id),
            "url": self.storage.get_file_url(
                upload_file.key, download_name=upload_file.name
            ),
        }

    # ------------------------------------------------------------------ #
    #  编辑（双快照：原始版本 + 最新版本各保留一份）
    # ------------------------------------------------------------------ #
    def save_content(
        self,
        account_id,
        entry_id,
        *,
        content: str,
        base_version: str = "",
    ) -> dict:
        """保存文本编辑为**当前版本**（双快照模型）。

        - ``base_version`` = 客户端读取时的 ``upload_file_id``；与当前版本不一致
          说明文件已被修改（用户手动改过 / 另一处保存）→ 拒绝覆盖。
        - 首次编辑：把当时的当前版本记为**原始快照**（``original_upload_file_id``）。
        - 每次保存新建 ``UploadFile``（计配额）；被取代的中间版本静默清理
          （对象 + 记录 + 配额），保证任一时刻只占「原始 + 最新」两份。
        """
        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder or not entry.upload_file_id:
            raise ValidateErrorException("不是可编辑的文件")
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        current = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == entry.upload_file_id)
            .one_or_none()
        )
        if current is None:
            raise NotFoundException("文件不存在")

        extension = (getattr(current, "extension", "") or "").strip().lower()
        if not extension:
            name = str(getattr(current, "name", "") or "")
            extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if extension not in _TEXT_EDIT_EXTS:
            raise ValidateErrorException(
                f"该文件类型不支持在线编辑：{extension or '未知'}"
            )
        return self.save_file_bytes(
            account_id,
            entry_id,
            content=content.encode("utf-8"),
            base_version=base_version,
        )

    def save_file_bytes(
        self,
        account_id,
        entry_id,
        *,
        content: bytes,
        base_version: str = "",
    ) -> dict:
        """保存编辑后的文件字节为当前版本（双快照模型；**内部受信入口**）。

        不做文件类型白名单——类型边界由调用方（`DocumentEditService` /
        `edit_document` 工具）负责；HTTP 用户端点仍走 `save_content`（文本白名单）。
        """
        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder or not entry.upload_file_id:
            raise ValidateErrorException("不是可编辑的文件")
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        current = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == entry.upload_file_id)
            .one_or_none()
        )
        if current is None:
            raise NotFoundException("文件不存在")

        normalized_base = str(base_version or "").strip()
        if not normalized_base:
            raise ValidateErrorException("缺少 base_version（请重新读取文件后重试）")
        if normalized_base != str(entry.upload_file_id):
            raise ValidateErrorException("文件已被修改，请重新读取后重试（避免覆盖较新的内容）")

        return self._write_current_version(
            account_id,
            entry,
            content=content,
            filename=current.name,
            mime_type=getattr(current, "mime_type", "") or None,
            extension=(getattr(current, "extension", "") or "").strip().lower(),
        )

    def restore_original(self, account_id, entry_id) -> dict:
        """用**原始快照**覆盖当前内容（双快照模型）。"""
        entry = self._get_owned_entry(account_id, entry_id)
        if entry.is_folder or not entry.upload_file_id:
            raise ValidateErrorException("不是可恢复的文件")
        if not entry.original_upload_file_id:
            raise ValidateErrorException("该文件没有可恢复的原始版本")
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        original = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == entry.original_upload_file_id)
            .one_or_none()
        )
        if original is None:
            raise NotFoundException("原始版本不存在")
        content = self._read_upload_file_bytes(original)
        return self._write_current_version(
            account_id,
            entry,
            content=content,
            filename=original.name,
            mime_type=getattr(original, "mime_type", "") or None,
            extension=(getattr(original, "extension", "") or "").strip().lower(),
        )

    def _read_upload_file_bytes(self, upload_file: UploadFile) -> bytes:
        import os
        import tempfile

        fd, tmp_path = tempfile.mkstemp()
        os.close(fd)
        try:
            self.storage.download_file(upload_file.key, tmp_path)
            with open(tmp_path, "rb") as fh:
                return fh.read()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _write_current_version(
        self,
        account_id,
        entry: FileCenterEntry,
        *,
        content: bytes,
        filename: str,
        mime_type: str | None,
        extension: str,
    ) -> dict:
        """写入新的当前版本并清理被取代的中间版本（编辑写入的唯一内部入口）。"""
        previous_id = entry.upload_file_id
        original_missing = entry.original_upload_file_id is None
        upload_file = self.storage.upload_bytes(
            filename=filename,
            content=content,
            account_id=account_id,
            mime_type=mime_type or None,
            folder="file-center-edits",
        )
        # storage 层的 BaseService.create → auto_commit 提交后会 remove scoped session：
        # 此时 entry 已是 detached，直接赋值不会落库（2026-10-19 真机验收实测：
        # ops 返回成功但文件中心指针不变、编辑内容读不回来）。必须先 merge 回 session
        # 再写指针——与 BaseService.update 的既有处理同源。
        entry = db.session.merge(entry)
        if original_missing and previous_id is not None:
            entry.original_upload_file_id = previous_id
        entry.upload_file_id = upload_file.id
        db.session.commit()

        # 中间版本（非原始快照）不保留：静默清理对象 + 记录 + 配额
        if previous_id is not None and str(previous_id) != str(entry.original_upload_file_id):
            previous = (
                db.session.query(UploadFile)
                .filter(UploadFile.id == previous_id)
                .one_or_none()
            )
            if previous is not None:
                self._purge_upload_file_record(account_id, previous)

        return {
            "ok": True,
            "entry_id": str(entry.id),
            "upload_file_id": str(upload_file.id),
            "name": entry.name,
            "extension": extension,
            "url": self.storage.get_file_url(upload_file.key, download_name=entry.name),
        }

    def _purge_upload_file_record(self, account_id, upload_file: UploadFile) -> None:
        """静默清理被取代的中间版本（**不进回收站**）：对象 → 配额 → 记录。

        双快照模型下中间版本不是用户资产，只是本次编辑的前态；每步失败只记日志，
        不影响已提交的新版本。
        """
        backend = (getattr(upload_file, "storage_backend", "") or "").strip()
        if backend == "desktop_local":
            # 本机中间版本：移入本机回收站；从未计入云端配额，不释放配额。
            try:
                from internal.service.local_kb_storage_service import delete_local_kb_file

                delete_local_kb_file(
                    account_id=account_id,
                    path=str(upload_file.key or ""),
                    device_id=str(getattr(upload_file, "device_id", "") or ""),
                )
            except Exception:  # noqa: BLE001
                logger.warning("清理本机中间版本失败 key=%s", upload_file.key, exc_info=True)
        else:
            try:
                self.storage.delete_object(
                    upload_file.key,
                    backend=backend or None,
                )
            except Exception:  # noqa: BLE001
                logger.warning("清理中间版本对象失败 key=%s", upload_file.key, exc_info=True)
            try:
                if self.storage_quota_service is not None:
                    self.storage_quota_service.release_usage(
                        account_id, int(upload_file.size or 0)
                    )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "释放中间版本配额失败 upload_file_id=%s", upload_file.id, exc_info=True
                )
        try:
            db.session.delete(upload_file)
            db.session.commit()
        except Exception:  # noqa: BLE001
            db.session.rollback()
            logger.warning(
                "删除中间版本记录失败 upload_file_id=%s", upload_file.id, exc_info=True
            )

    def save_artifact(
        self,
        account_id,
        *,
        name: str,
        content: str,
        parent_id=None,
        folder: str = "产物",
    ) -> dict:
        """把一段文本保存为文件中心的产物（默认落 `产物/` 目录，不存在则创建）。"""
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        if parent_id is None:
            parent_id = ensure_path(account_id, [folder])
        upload_file = self.storage.upload_bytes(
            filename=self._validate_name(name),
            content=str(content).encode("utf-8"),
            account_id=account_id,
            folder="artifacts",
        )
        entry = self.import_upload_file(
            account_id,
            upload_file_id=upload_file.id,
            parent_id=parent_id,
            name=upload_file.name,
            source="artifact",
        )
        return {
            "ok": True,
            "entry_id": str(entry.id),
            "upload_file_id": str(upload_file.id),
            "name": entry.name,
        }

    def save_generated_asset(
        self,
        account_id,
        *,
        filename: str,
        content: bytes,
        mime_type: str | None = None,
        folder: str = "generated-images",
        asset_folder: str = "产物",
    ) -> dict:
        """把生成的媒体资产落库并挂入文件中心，返回 upload_file / entry / url。

        供图片、视频、文本等产物写入点**统一调用**：避免各处各写一套「建记录 + 入树」。
        """
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        upload_file = self.storage.upload_bytes(
            filename=filename,
            content=content,
            account_id=account_id,
            mime_type=mime_type,
            folder=folder,
        )
        parent_id = ensure_path(account_id, [asset_folder])
        try:
            entry = self.import_upload_file(
                account_id,
                upload_file_id=upload_file.id,
                parent_id=parent_id,
                # 生成的产物天然会重名（同一脚本反复跑、同一工具反复出片）。上传路径走
                # _dedupe_name，Agent 产物路径此前漏了它——同级同名直接抛错并被下面
                # 的 except 吞成 warning，产物在「产物/」里**静默消失**（2026-10-19 验收
                # 实测：e2e_report.txt 第二次运行即命中）。与上传同语义自动改名，不打断。
                name=self._dedupe_name(account_id, parent_id, upload_file.name),
                source="artifact",
            )
        except Exception:
            # 入树失败不影响产物本身返回（对象与记录已落库，可在「全部文件」中导入）
            logger.warning("生成产物入文件中心失败", exc_info=True)
            entry = None
        return {
            "upload_file": upload_file,
            "entry": entry,
            "url": self.storage.get_file_url(
                upload_file.key, download_name=upload_file.name
            ),
        }

    def upload_and_import(self, account, *, file, parent_id=None) -> FileCenterEntry:
        """用户主动上传：物理落库（含配额校验）并挂入文件中心指定目录。

        与 `save_generated_asset`（Agent 产物写入）互补：本方法是**用户在文件中心
        手动上传**的统一入口。重名自动加序号后缀（`name(1).ext`），不打断上传。
        """
        if self.storage is None:
            raise ValidateErrorException("存储服务不可用")
        if parent_id is not None:
            self._get_owned_entry(account.id, parent_id, expect_folder=True)
        upload_file = self.storage.upload_file(file, account=account)
        name = self._dedupe_name(account.id, parent_id, upload_file.name)
        return self.import_upload_file(
            account.id,
            upload_file_id=upload_file.id,
            parent_id=parent_id,
            name=name,
            source="upload",
        )

    # ------------------------------------------------------------------ #
    #  内部工具
    # ------------------------------------------------------------------ #
    def _file_info_map(self, upload_file_ids) -> dict:
        """批量把 upload_file id 映射为 {url, size, mime_type}；生成失败的 url 为 None。

        一次查询同时供列表展示（大小/类型）与打开（URL），避免两次查表。
        """
        info_map: dict = {}
        ids = [i for i in upload_file_ids if i]
        if not ids or self.storage is None:
            return info_map
        rows = db.session.query(UploadFile).filter(UploadFile.id.in_(ids)).all()
        for row in rows:
            try:
                url = self.storage.get_file_url(row.key, download_name=row.name)
            except Exception:
                url = None
            info_map[str(row.id)] = {
                "url": url,
                "size": int(row.size or 0),
                "mime_type": row.mime_type or "",
            }
        return info_map

    def _recycle_file(
        self, account_id, entry: FileCenterEntry, deleted_by_type: str, retention_days
    ) -> None:
        if entry.upload_file_id and self.recycle_bin_service is not None:
            # 文件中心上传可被「加入知识库」复用同一个 upload_file；此时删文件中心
            # 节点只能移除组织层，不能把知识库仍引用的底层文件一起回收。
            from internal.model import KnowledgeDocument

            shared = (
                db.session.query(KnowledgeDocument.id)
                .filter(KnowledgeDocument.upload_file_id == entry.upload_file_id)
                .first()
            )
            if shared is not None:
                logger.info(
                    "文件中心节点与知识库共用底层文件，仅移除节点 entry=%s upload_file=%s",
                    entry.id, entry.upload_file_id,
                )
                return
            self.recycle_bin_service.delete_resource(
                resource_type="upload_file",
                resource_id=entry.upload_file_id,
                resource_name=entry.name,
                deleted_by=account_id,
                deleted_by_type=deleted_by_type,
                retention_days=retention_days,
            )

    def _collect_descendant_folder_entries(self, account_id, root_id) -> list[FileCenterEntry]:
        result: list[FileCenterEntry] = []
        frontier = [root_id]
        while frontier:
            rows = (
                db.session.query(FileCenterEntry)
                .filter(
                    FileCenterEntry.account_id == account_id,
                    FileCenterEntry.parent_id.in_(frontier),
                    FileCenterEntry.is_folder.is_(True),
                )
                .all()
            )
            result.extend(rows)
            frontier = [r.id for r in rows]
        return result

    def _collect_descendant_file_entries(self, account_id, root_id) -> list[FileCenterEntry]:
        folder_ids = [root_id] + [
            e.id for e in self._collect_descendant_folder_entries(account_id, root_id)
        ]
        return (
            db.session.query(FileCenterEntry)
            .filter(
                FileCenterEntry.account_id == account_id,
                FileCenterEntry.parent_id.in_(folder_ids),
                FileCenterEntry.is_folder.is_(False),
            )
            .all()
        )

    @staticmethod
    def _validate_name(name: str) -> str:
        text = str(name or "").strip()
        if not text:
            raise ValidateErrorException("名称不能为空")
        if len(text) > _MAX_NAME_LEN:
            raise ValidateErrorException("名称过长")
        if "/" in text or "\\" in text:
            raise ValidateErrorException("名称不能包含路径分隔符")
        return text

    def _get_owned_entry(
        self, account_id, entry_id, *, expect_folder: bool = False
    ) -> FileCenterEntry:
        entry = (
            db.session.query(FileCenterEntry)
            .filter(
                FileCenterEntry.id == entry_id,
                FileCenterEntry.account_id == account_id,
            )
            .one_or_none()
        )
        if entry is None:
            raise NotFoundException("目标不存在")
        if expect_folder and not entry.is_folder:
            raise ValidateErrorException("目标不是目录")
        return entry

    def _assert_no_conflict(
        self, account_id, parent_id, name: str, *, exclude_id=None
    ) -> None:
        query = db.session.query(FileCenterEntry).filter(
            FileCenterEntry.account_id == account_id,
            FileCenterEntry.name == name,
        )
        if parent_id is None:
            query = query.filter(FileCenterEntry.parent_id.is_(None))
        else:
            query = query.filter(FileCenterEntry.parent_id == parent_id)
        if exclude_id is not None:
            query = query.filter(FileCenterEntry.id != exclude_id)
        if query.one_or_none() is not None:
            raise ValidateErrorException("同级已存在同名节点")

    def _dedupe_name(self, account_id, parent_id, name: str) -> str:
        """同级重名时生成 `name(1).ext` 形式的新名称（上传场景不打断用户）。"""

        def occupied(candidate: str) -> bool:
            query = db.session.query(FileCenterEntry.id).filter(
                FileCenterEntry.account_id == account_id,
                FileCenterEntry.name == candidate,
            )
            if parent_id is None:
                query = query.filter(FileCenterEntry.parent_id.is_(None))
            else:
                query = query.filter(FileCenterEntry.parent_id == parent_id)
            return query.first() is not None

        base = self._validate_name(name)
        if not occupied(base):
            return base
        stem, dot, ext = base.rpartition(".")
        if not dot:  # 无扩展名：整体当主名
            stem, ext = base, ""
        for i in range(1, 100):
            candidate = f"{stem}({i}).{ext}" if ext else f"{stem}({i})"
            if not occupied(candidate):
                return candidate
        raise ValidateErrorException("同名文件过多，请先整理目录后再上传")

    def _assert_not_cycle(self, entry: FileCenterEntry, new_parent_id) -> None:
        """沿 new_parent_id 向上回溯，若遇到 entry 自身即为成环。"""
        cursor = new_parent_id
        seen = set()
        while cursor is not None:
            if str(cursor) == str(entry.id):
                raise ValidateErrorException("不能移动到自身或其子目录下")
            if cursor in seen:
                raise ValidateErrorException("目录结构异常（存在环）")
            seen.add(cursor)
            parent = (
                db.session.query(FileCenterEntry.parent_id)
                .filter(
                    FileCenterEntry.id == cursor,
                    FileCenterEntry.account_id == entry.account_id,
                )
                .one_or_none()
            )
            cursor = parent[0] if parent is not None else None
