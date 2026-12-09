# 实施计划：本机目录授权链路收口（API 侧）

> 2026-12-09。对应 AB 报告 §7.1「`needs_scope_grant` 机制在 API 侧根本不存在」的修复。

## 一、实测到的事实（先破三个假设）

| 假设 | 实测结果 |
|---|---|
| 「API 侧没有目录校验」 | **worker 有校验**：`os_file_task` 读 `E:\` 返回 `{"ok": false, "error": "目录越界（安全根 C:\\Users\\Administrator）"}` |
| 「授权机制没接通」 | **通的**：`SessionScopeService.grant(scope_root="E:\\")` → `_inject_session_scopes` 注入 → worker 放行，实测读出 E 盘目录 |
| 「os_terminal 会拦越界」 | **不拦**：`cwd="E:\\"` 被静默回退到 `C:\Users\Administrator` 且 `ok: true`；命令内容 `dir E:\` 直接执行成功 |

**真正缺的是两件事**：
1. 越界错误是**裸文本**，没有 `error_code: needs_scope_grant`，模型不知道可以调 `os_workspace_scope`；
2. `cwd` 被静默回退，模型/用户都不知道实际执行目录变了（`ok: true` 掩盖了降级）。

## 二、设计决策（为什么不做「第二套路径校验」）

路径边界判定必须**单一权威**。worker 运行在用户机器上，只有它知道该机器的 `safe_root`、盘符布局、授权根叠加后的真实边界。若 API 侧再写一套白名单：

- 需要把 `safe_root` 同步到 API（设备注册上报 or 从错误文本学习）——一个会过期的缓存；
- 缓存漂移会造成「API 放行、worker 拒绝」或反过来的双重真相源；
- 用户改客户端配置后 API 侧不知道。

**所以 API 侧的职责是「信号转译 + 前置白名单加速」，不是重新实现判定**：

| 层 | 职责 |
|---|---|
| worker（权威） | 判定路径是否在 `safe_root ∪ session_scopes` 内 |
| API 侧（本次） | ① 把 worker 的裸文本越界错误转成 `needs_scope_grant` 结构化信号 + 可申请的路径；② 对**已在授权根内**的路径标注免申请，避免模型重复申请；③ 把 `cwd` 静默回退变成显式提示 |

## 三、改动清单

### 3.1 新增 `api/internal/service/host_scope_guard.py`（单一权威）

```python
SCOPE_VIOLATION_MARKER = "目录越界"   # worker 现有文案的稳定片段

def annotate_scope_violation(result, *, requested_path, session_scopes) -> dict:
    """worker 返回「目录越界」时，转成 needs_scope_grant 结构化信号。

    - 保留原始 error 文本（可追溯）
    - 置 error_code="needs_scope_grant"
    - 置 scope_path=从错误文本解析出的安全根，或 requested_path
    - 追加一句明确指引（调 os_workspace_scope(path=..., reason=...)）
    - 若 requested_path 已在授权根内但 worker 仍拒绝 → error_code 保持，
      附 grant_mismatch 标记（说明 worker 与 DB 不一致，需排查）
    """

def annotate_cwd_fallback(result, *, requested_cwd) -> dict:
    """os_terminal 的 cwd 被 worker 回退到安全根时，显式告知模型。

    worker 返回的 cwd 与请求不一致且 ok=True 时追加：
    「实际执行目录已回退到 X（请求的 Y 在安全根外）；如需在 Y 执行，
     先用 os_workspace_scope 申请。」
    """
```

### 3.2 挂到 `call_host_worker` / `stream_host_worker` 唯一出口

与 `annotate_desktop_unavailable` 并列（同处出口，顺序：desktop → scope → cwd）。
所有本机工具自动获得，不在单个工具里各写一遍。

### 3.3 `os_workspace_scope` 工具改进

- 已授权目录重复申请时返回「已在授权列表」，不重复落库；
- 授权成功后回传 `scope_root` 与当前全部活跃根，让模型知道边界。

### 3.4 `os_terminal` 描述补一句诚实说明

明确「命令**内容**中的路径不受安全根限制（shell 天然可访问全盘）；安全根只约束工作目录」。
这是设计限制，写清楚比假装有保护更重要。

## 四、验收

| 用例 | 期望 |
|---|---|
| `os_file_task` 读 `E:\`（无授权） | `error_code=needs_scope_grant`，`scope_path` 可解析，error 含「用 os_workspace_scope」 |
| 同上，先 grant `E:\` | `ok=true`，正常返回目录 |
| `os_terminal` 的 `cwd="E:\"`（无授权） | `ok=true` 但**追加** `cwd_fallback` 提示，含实际目录与申请指引 |
| `os_terminal` `command="dir E:\"` | 能执行（设计限制），描述里已说明 |
| 业务错误（文件不存在） | 不被误标为 needs_scope_grant |

## 五、不做

- 不在 API 侧重复实现路径判定（理由见 §二）；
- 不缓存 `safe_root`（会过期，造成双重真相源）；
- 不拦 `os_terminal` 命令内容里的路径（无法可靠解析 shell；改由描述诚实说明 + 授权机制覆盖）。
