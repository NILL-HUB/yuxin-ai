# 图片上传大小上限（单一权威）：前端在选文件时提示，后端在读取前拒绝。
# 10MB 覆盖手机原图与常见截图；更大的「图片」通常不是有效视觉输入，
# 而原实现只有全局 200MB，会把整个文件读进内存（OOM 风险）。
MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_IMAGE_UPLOAD_MB = 10
# 单次 multipart 直传的存储层硬上限（大文件走分片上传；具体账号单文件上限见套餐权益）
MAX_DIRECT_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_DIRECT_UPLOAD_MB = MAX_DIRECT_UPLOAD_BYTES // (1024 * 1024)

# 允许上传的文件类型
ALLOWED_IMAGE_EXTENSION = ["jpg", "jpeg", "png", "webp", "gif", "svg"]
ALLOWED_DOCUMENT_EXTENSION = ["markdown", "md", "doc", "docx", "ppt", "pptx", "txt", "pdf", "csv", "xlsx", "xls", "html", "htm"]
ALLOWED_VIDEO_EXTENSION = ["mp4", "mov", "avi", "mkv", "webm"]
ALLOWED_AUDIO_EXTENSION = ["mp3", "wav", "m4a", "aac", "flac"]
# 安装包（管理员上传 App 安装包，供 /client-downloads 下发）
ALLOWED_PACKAGE_EXTENSION = ["apk", "ipa", "exe", "dmg", "msi", "zip"]

# 媒体类型 -> 允许的扩展名列表
MEDIA_TYPE_EXTENSIONS = {
    "document": ALLOWED_DOCUMENT_EXTENSION,
    "image": ALLOWED_IMAGE_EXTENSION,
    "video": ALLOWED_VIDEO_EXTENSION,
    "audio": ALLOWED_AUDIO_EXTENSION,
    # package 不并入 mixed 知识库上传：安装包只走管理员上传通道，
    # 避免用户把 exe/apk 当知识库素材传进来。
    "package": ALLOWED_PACKAGE_EXTENSION,
}


def allowed_extensions_for_base_type(base_type: str) -> list[str]:
    """按知识库板块类型返回允许的扩展名列表。

    mixed 或不认识的类型返回知识库可上传扩展名的并集，保证存量库可继续上传。

    **安装包扩展名（apk/exe/dmg…）只走管理员上传通道**，不并入 mixed——
    否则用户可以把 exe/apk 当知识库素材传进来（安全与解析都不适用）。
    """
    if base_type in MEDIA_TYPE_EXTENSIONS:
        return list(MEDIA_TYPE_EXTENSIONS[base_type])
    merged: list[str] = []
    for media_type, extensions in MEDIA_TYPE_EXTENSIONS.items():
        if media_type == "package":
            continue
        for ext in extensions:
            if ext not in merged:
                merged.append(ext)
    return merged


def media_type_for_extension(extension: str) -> str:
    """根据扩展名反查媒体类型；未知类型归入 document。"""
    ext = (extension or "").strip().lower().lstrip(".")
    for media_type, extensions in MEDIA_TYPE_EXTENSIONS.items():
        if ext in extensions:
            return media_type
    return "document"

