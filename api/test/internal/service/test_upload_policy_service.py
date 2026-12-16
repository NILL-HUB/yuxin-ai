"""上传入口统一策略测试（文件名/类型/大小口径）。"""
from io import BytesIO
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import FileStorage

from internal.exception import ValidateErrorException
from internal.service.upload_policy_service import (
    UploadPolicyService,
    check_extension_allowed,
    normalize_upload_filename,
)


def test_normalize_filename_strips_path_and_control_chars():
    assert normalize_upload_filename("C:\\tmp\\..\\报告.PDF") == "报告.PDF"
    assert normalize_upload_filename("  a\x00b.txt  ") == "ab.txt"
    assert normalize_upload_filename("...") == "未命名"
    long_name = "a" * 300 + ".txt"
    normalized = normalize_upload_filename(long_name)
    assert len(normalized) == 255 and normalized.endswith(".txt")


def test_check_extension_unified_rules():
    assert check_extension_allowed("a.mp4", base_type="video")[0] is True
    assert check_extension_allowed("a.pdf", base_type="video")[0] is False
    assert check_extension_allowed("malware.exe", base_type="mixed")[0] is False
    assert check_extension_allowed("a.txt", only_image=True)[0] is False
    assert check_extension_allowed("a.png", only_image=True)[0] is True


def test_direct_upload_limit_uses_account_policy_and_hard_cap():
    quota = SimpleNamespace(resolve_max_file_size_bytes=lambda _aid: 15 * 1024 * 1024)
    policy = UploadPolicyService(storage_quota_service=quota)
    assert policy.resolve_direct_upload_limit("acc") == 15 * 1024 * 1024

    huge = SimpleNamespace(resolve_max_file_size_bytes=lambda _aid: 1024 ** 4)
    policy = UploadPolicyService(storage_quota_service=huge)
    assert policy.resolve_direct_upload_limit("acc") == 200 * 1024 * 1024


def test_validate_direct_upload_rejects_empty_and_oversized():
    quota = SimpleNamespace(resolve_max_file_size_bytes=lambda _aid: 5)
    policy = UploadPolicyService(storage_quota_service=quota)
    with pytest.raises(ValidateErrorException, match="空"):
        policy.validate_direct_upload(
            FileStorage(stream=BytesIO(b""), filename="empty.txt"), "acc"
        )
    with pytest.raises(ValidateErrorException, match="不能超过"):
        policy.validate_direct_upload(
            FileStorage(stream=BytesIO(b"123456"), filename="big.txt"), "acc"
        )

    name, size = policy.validate_direct_upload(
        FileStorage(stream=BytesIO(b"1234"), filename="ok.txt"), "acc"
    )
    assert name == "ok.txt" and size == 4
