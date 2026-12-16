"""用户文件中心响应 schema。"""
from marshmallow import Schema, fields, pre_dump


def _field(data, key, default=None):
    """兼容 ORM 对象与 dict 两种入参的取值。"""
    if isinstance(data, dict):
        return data.get(key, default)
    return getattr(data, key, default)


def _iso(value):
    """datetime → ISO8601 字符串（供前端 moment 解析）；已是字符串时原样返回。"""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


class FileCenterEntrySchema(Schema):
    id = fields.String()
    parent_id = fields.String(allow_none=True)
    name = fields.String()
    is_folder = fields.Boolean()
    upload_file_id = fields.String(allow_none=True)
    original_upload_file_id = fields.String(allow_none=True)
    source = fields.String()
    origin = fields.String(allow_none=True)
    url = fields.String(allow_none=True)
    # 文件大小（字节；目录为 None）与入树时间
    size = fields.Integer(allow_none=True)
    created_at = fields.String(allow_none=True)
    knowledge_references = fields.List(fields.Dict(), dump_default=list)
    in_my_assets = fields.Boolean(dump_default=False)

    @pre_dump
    def process_data(self, data, **kwargs):
        entry_id = _field(data, "id")
        parent_id = _field(data, "parent_id")
        upload_file_id = _field(data, "upload_file_id")
        original_upload_file_id = _field(data, "original_upload_file_id")
        return {
            "id": str(entry_id) if entry_id else None,
            "parent_id": str(parent_id) if parent_id else None,
            "name": _field(data, "name") or "",
            "is_folder": bool(_field(data, "is_folder", False)),
            "upload_file_id": str(upload_file_id) if upload_file_id else None,
            "original_upload_file_id": (
                str(original_upload_file_id) if original_upload_file_id else None
            ),
            "source": _field(data, "source") or "upload",
            "origin": _field(data, "origin"),
            "url": _field(data, "url"),
            "size": _field(data, "size"),
            "created_at": _iso(_field(data, "created_at")),
            "knowledge_references": _field(data, "knowledge_references", []) or [],
            "in_my_assets": bool(_field(data, "in_my_assets", False)),
        }


class FileCenterChildrenSchema(Schema):
    items = fields.List(fields.Nested(FileCenterEntrySchema))
    parent_id = fields.String(allow_none=True)