"""知识库存储位置枚举（本地 / 云端）。

**为什么单独成维**：`KnowledgeBaseType`（base_type）管「允许什么媒体类型」，
存储位置管「文件放哪」——两者正交：
- `cloud`（默认）：文件在云端对象存储（COS），占账号云端配额，任何端都能访问；
- `local`：文件**只存在于用户电脑上**（走桌面端读写，服务端只存路径与元数据），
  **不计入云端容量**；代价是绑定设备（桌面离线/换机时不可用）、解析需按需拉取字节。

用户需求（2026-10-14）：「用户可以自己选择是存本地还是存云端，存本地则不需要消耗云端
存储容量」。
"""

from enum import Enum


class StorageLocation(str, Enum):
    """知识库的存储位置。"""

    CLOUD = "cloud"
    LOCAL = "local"


__all__ = ["StorageLocation"]
