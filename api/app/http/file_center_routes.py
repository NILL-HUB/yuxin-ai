"""用户侧文件中心路由（/space/files/*）。"""
from uuid import UUID

_registered = False


def _uuid_arg(value):
    try:
        return UUID(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/space/files")
    async def file_center_list():
        from quart import request

        from app.http import asgi_app as a
        from internal.schema.file_center_schema import FileCenterChildrenSchema
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        parent_id = _uuid_arg(request.args.get("parent_id"))
        items = await a._to_thread(
            lambda: a._get_service(FileCenterService).list_children_view(
                account.id, parent_id=parent_id
            )
        )
        return a._ok(
            FileCenterChildrenSchema().dump(
                {"items": items, "parent_id": str(parent_id) if parent_id else None}
            )
        )

    @quart_app.get("/space/files/all")
    async def file_center_list_all():
        from quart import request

        from app.http import asgi_app as a
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        def _int_arg(name, default):
            raw = request.args.get(name)
            try:
                return int(raw) if raw is not None else default
            except (TypeError, ValueError):
                return default

        # 分页钳制（与 commerce/work_item 同一口径）：page≥1、page_size∈[1,100]。
        # 未钳制时 page_size=100000 会一次拉全表（接口实测 200 且耗时可放大）。
        from internal.exception import ValidateErrorException

        try:
            result = await a._to_thread(
                lambda: a._get_service(FileCenterService).list_all_files(
                    account_id=account.id,
                    page=max(_int_arg("page", 1), 1),
                    page_size=max(min(_int_arg("page_size", 20), 100), 1),
                    keyword=(request.args.get("keyword") or "").strip(),
                    source=(request.args.get("source") or "").strip(),
                )
            )
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/space/files/folders")
    async def file_center_mkdir():
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.schema.file_center_schema import FileCenterEntrySchema
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = {}
        raw_body = await request.get_json(silent=True)
        if isinstance(raw_body, dict):
            payload = raw_body
        try:
            entry = await a._to_thread(
                lambda: a._get_service(FileCenterService).mkdir(
                    account.id,
                    parent_id=_uuid_arg(payload.get("parent_id")),
                    name=str(payload.get("name") or ""),
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(FileCenterEntrySchema().dump(entry))

    @quart_app.patch("/space/files/<string:entry_id>")
    async def file_center_update(entry_id):
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.schema.file_center_schema import FileCenterEntrySchema
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = {}
        raw_body = await request.get_json(silent=True)
        if isinstance(raw_body, dict):
            payload = raw_body
        service = a._get_service(FileCenterService)
        try:
            if "parent_id" in payload:
                entry = await a._to_thread(
                    lambda: service.move(
                        account.id, UUID(entry_id), _uuid_arg(payload.get("parent_id"))
                    )
                )
            else:
                entry = await a._to_thread(
                    lambda: service.rename(
                        account.id, UUID(entry_id), str(payload.get("name") or "")
                    )
                )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(FileCenterEntrySchema().dump(entry))

    @quart_app.get("/space/files/<string:entry_id>/structure")
    async def file_center_structure(entry_id):
        """读取办公文档的结构化内容（工作台表格/幻灯片编辑器用；含 base_version）。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.document_edit_service import DocumentEditService
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        def _load():
            record = a._get_service(FileCenterService).read_file_bytes(
                account.id, UUID(entry_id)
            )
            structure = a._get_service(DocumentEditService).read_structure(
                record["name"], record["content"]
            )
            return {
                "entry_id": str(entry_id),
                "name": record["name"],
                "extension": record["extension"],
                "base_version": record["upload_file_id"],
                "structure": structure,
            }

        try:
            result = await a._to_thread(_load)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/space/files/<string:entry_id>/ops")
    async def file_center_apply_ops(entry_id):
        """应用结构化编辑操作（工作台可视化编辑器用；与 edit_document 工具同一引擎）。"""
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.document_edit_service import DocumentEditService
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        raw_body = await request.get_json(silent=True)
        payload = raw_body if isinstance(raw_body, dict) else {}
        ops = payload.get("ops")
        if not isinstance(ops, list) or not ops:
            return a._json_resp(
                code="validate_error", message="ops 不能为空", data=None, status=400
            )
        base_version = str(payload.get("base_version") or "").strip()

        def _apply():
            file_center = a._get_service(FileCenterService)
            record = file_center.read_file_bytes(account.id, UUID(entry_id))
            edited = a._get_service(DocumentEditService).apply_edits(
                record["name"], record["content"], ops
            )
            return file_center.save_file_bytes(
                account.id,
                UUID(entry_id),
                content=edited,
                base_version=base_version,
            )

        try:
            result = await a._to_thread(_apply)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/space/files/<string:entry_id>/content")
    async def file_center_save_content(entry_id):
        """保存文本编辑为当前版本（双快照：原始版本保留、base_version 乐观锁防覆盖）。"""
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        raw_body = await request.get_json(silent=True)
        payload = raw_body if isinstance(raw_body, dict) else {}
        content = payload.get("content")
        if not isinstance(content, str):
            return a._json_resp(
                code="validate_error", message="content 必须是字符串", data=None, status=400
            )
        try:
            result = await a._to_thread(
                lambda: a._get_service(FileCenterService).save_content(
                    account.id,
                    UUID(entry_id),
                    content=content,
                    base_version=str(payload.get("base_version") or ""),
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/space/files/<string:entry_id>/restore-original")
    async def file_center_restore_original(entry_id):
        """用原始快照覆盖当前内容（双快照模型）。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                lambda: a._get_service(FileCenterService).restore_original(
                    account.id, UUID(entry_id)
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.delete("/space/files/<string:entry_id>")
    async def file_center_delete(entry_id):
        from app.http import asgi_app as a
        from internal.exception import NotFoundException
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                lambda: a._get_service(FileCenterService).delete_node(
                    account.id, UUID(entry_id)
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        return a._ok(result or {"deleted": True})

    @quart_app.get("/space/files/<string:entry_id>/knowledge-options")
    async def file_center_knowledge_options(entry_id):
        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                lambda: a._get_service(FileCenterService).list_add_to_knowledge_options(
                    account, UUID(entry_id)
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        except (TypeError, ValueError):
            return a._json_resp(
                code="validate_error", message="文件条目 ID 不合法", status=400
            )
        return a._ok(result)

    @quart_app.post("/space/files/<string:entry_id>/add-to-knowledge-base")
    async def file_center_add_to_knowledge_base(entry_id):
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        raw = await request.get_json(silent=True)
        payload = raw if isinstance(raw, dict) else {}
        knowledge_base_id = _uuid_arg(payload.get("knowledge_base_id"))
        if knowledge_base_id is None:
            return a._json_resp(
                code="validate_error", message="请选择要加入的知识库", status=400
            )
        partition_raw = payload.get("partition_id")
        partition_id = _uuid_arg(partition_raw) if partition_raw else None
        if partition_raw and partition_id is None:
            return a._json_resp(
                code="validate_error", message="分区 ID 不合法", status=400
            )
        try:
            result = await a._to_thread(
                lambda: a._get_service(FileCenterService).add_entry_to_knowledge_base(
                    account,
                    UUID(entry_id),
                    knowledge_base_id,
                    partition_id=partition_id,
                    confirm_duplicate=bool(payload.get("confirm_duplicate")),
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        except (TypeError, ValueError):
            return a._json_resp(
                code="validate_error", message="文件条目 ID 不合法", status=400
            )
        return a._ok(result)

    @quart_app.post("/space/files/import")
    async def file_center_import():
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.schema.file_center_schema import FileCenterEntrySchema
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = {}
        raw_body = await request.get_json(silent=True)
        if isinstance(raw_body, dict):
            payload = raw_body
        upload_file_id = _uuid_arg(payload.get("upload_file_id"))
        if upload_file_id is None:
            return a._json_resp(
                code="validate_error", message="upload_file_id 无效", status=400
            )
        try:
            service = a._get_service(FileCenterService)
            entry = await a._to_thread(
                lambda: service.import_upload_file(
                    account.id,
                    upload_file_id=upload_file_id,
                    parent_id=_uuid_arg(payload.get("parent_id")),
                    name=str(payload.get("name") or ""),
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        view = await a._to_thread(lambda: service.entry_view(entry))
        return a._ok(FileCenterEntrySchema().dump(view))

    @quart_app.post("/space/files/upload")
    async def file_center_upload():
        """用户主动上传文件到文件中心（multipart：file + 可选 parent_id）。

        与 `/upload-files/*`（管理员专用通用上传）不同：本端点归属用户端，
        物理落库走 `RuntimeStorageProxy`（含配额校验），并挂入虚拟目录树。
        重名自动加序号后缀，不打断上传。
        """
        from quart import request

        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.schema.file_center_schema import FileCenterEntrySchema
        from internal.service.file_center_service import FileCenterService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        # 代码层上限（与 CosService/LocalStorageService 的 15MB 同源）：在解析
        # multipart 之前先按 Content-Length 拒绝，避免把超大请求读进内存。
        # 直连 API 端口时这是第一道拦截；经 nginx 时超过 15M 会先被 nginx 413
        # （HTML），代码层无法越过的边界见报告。
        from internal.service.cos_service import (
            MAX_UPLOAD_FILE_BYTES,
            UPLOAD_SIZE_LIMIT_MB,
        )

        if (
            request.content_length
            and request.content_length > MAX_UPLOAD_FILE_BYTES + 1024 * 1024
        ):
            return a._json_resp(
                code="validate_error",
                message=f"文件大小不能超过 {UPLOAD_SIZE_LIMIT_MB}MB",
                status=400,
            )

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return a._json_resp(
                code="validate_error",
                message="请选择要上传的文件",
                data={"file": ["请选择要上传的文件"]},
                status=400,
            )
        form = await request.form
        parent_id = _uuid_arg(form.get("parent_id"))
        try:
            service = a._get_service(FileCenterService)
            entry = await a._to_thread(
                lambda: service.upload_and_import(
                    account, file=file, parent_id=parent_id
                )
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        view = await a._to_thread(lambda: service.entry_view(entry))
        return a._ok(FileCenterEntrySchema().dump(view))
