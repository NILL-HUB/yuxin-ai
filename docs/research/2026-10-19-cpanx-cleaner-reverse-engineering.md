# 「极智 C 盘清理」逆向记录（2026-10-19）

> **非权威区**：本文是调研快照，只代表当时的分析结论，不代表系统现状。
> 现行实现以 `docs/prd/modules/08-os-automation.md` 与代码为准。

## 背景与边界

用户在本机安装了「极智 C 盘清理」（`D:\CPanx\CPanx.exe`，Qt5 套件，厂商
"深圳极智生活科技有限公司" / Shenzhen Life Tech），希望把它的 C 盘清理能力做成
平台可调用的工具（小钰调用）。

分析边界（已遵守）：

- **仅静态分析 + 本机只读观测**：不改写被测程序、不绕过会员/授权校验、不复制其代码或规则数据；
- 产物是**独立实现**的清理引擎（`api/scripts/os_cleanup.py`），分类与安全边界自行设计，
  只借鉴"清理哪些位置是安全的"这一事实性认知。

> 注意：`%APPDATA%\SysCleanPro`（产品名「360清理Pro」）是另一个程序，与本任务目标无关，
> 分析过程中已排除。

## 程序结构

| 位置 | 内容 |
|---|---|
| `D:\CPanx\CPanx.exe` | 主程序（Qt5，含清理/重复文件/隐私/大文件/软件搬家/压缩/碎片整理等模块） |
| `D:\CPanx\CleanerCore.dll` | 垃圾清理引擎（内置系统垃圾路径、回收站、WinSxS/DriverStore 处理） |
| `D:\CPanx\data\rubbish.dat` | 软件清理规则库（404 KB，位移密码加密） |
| `D:\CPanx\data\scrule.dat` | 软件搬家/压缩的过滤规则（签名白名单、`path_prefix`、`min_size` 等） |
| `D:\CPanx\data\privacyrule.dat` / `duprule.dat` / `imcrule.dat` | 隐私清理 / 重复文件 / 聊天软件清理规则 |
| `%APPDATA%\LifeTech\Common\1\cleaner.db` | **真实扫描结果库**（68 MB，32.9 万条命中记录） |
| `D:\CPanx\log\cleaner_core_cache.dat` | 引擎清理缓存（上次清理时间、失败的 oemXX.inf 列表等） |

## 规则库加密方式（已解密）

`rubbish.dat` / `scrule.dat` / `privacyrule.dat` / `duprule.dat` 均为同一套**逐字节位移密码**：

- 对**可打印 ASCII（0x20–0x7E）**：`明文 = 32 + ((密文 - 32 + shift) % 95)`，
  其中 `shift` 由 `密文 % 8` 决定：`{0:0, 1:0, 2:12, 3:12, 4:8, 5:8, 6:4, 7:4}`；
- 字节 > 0x7E（中文 GBK 区）保持原值，另行编码，未用于本次实现；
- 记录分隔符为 `0x1E`，字段形如 `key<RS>:<RS>value<RS>,`，整体是"无引号的 JSON"。

解密后可见 `rubbish.dat` 的结构（节选）：

```
{version:1.0.5, filter:{suffixs:[ppt,doc,xls,...,dwg,dwf]},
 group:[{id:1, name:<中文>, des:<中文>,
   software:[{id:1, name:Edge浏览器, kill_process_names:[msedge.exe],
     install_info:{reg:[{key_path:HKEY_...\Uninstall\Microsoft Edge, value_name:UninstallString}, ...],
                   path:[...]}}, ...]}]}
```

`scrule.dat`（软件搬家/压缩过滤）解出的是安全判据：签名白名单（Microsoft Windows /
Shenzhen Life Tech Ltd 等）、`path_prefix:[windir\]`、`names:[Microsoft (?:Office|365).*]`、
`min_exe_cnt:1`、`min_size:5242880`、`is_only_sys_disk:true`——即"带微软或自家签名的、
装在 Windows 目录下的、体积超过阈值的程序才允许被判定为可搬家/可压缩"。

## 清理范围（由扫描结果库交叉确认）

`cleaner.db` 的 `f_scan_result_tmp` 表按 `group_id` / `software_id` 记录了实际命中的文件。
归纳出的分类与命中规模（本机实测）：

| 分类（推断） | 命中示例 | 规模 |
|---|---|---|
| 系统临时文件 | `%TEMP%`、`%LOCALAPPDATA%\Temp`、`C:\Windows\Temp`（含 `Local Settings\Temp` 别名重复计数） | 85,684 项 / 31 GB |
| 系统回收站 | 各盘 `$RECYCLE.BIN\S-1-5-21-…` | 216,316 项 / 8.2 GB |
| 虚拟内存/休眠 | `pagefile.sys`、`$pagefile.sys$` | 2 项 / 26.9 GB |
| Windows 更新缓存 | `C:\Windows\SoftwareDistribution\Download\*` | 含在 21,859 项内 |
| 系统日志 | `C:\Windows\System32\LogFiles\WMI\*.etl`、`PFRO.log`、`setupact.log` | 242 项 / 268 MB |
| 崩溃转储 | `%LOCALAPPDATA%\CrashDumps\*.dmp` | 27 项 / 1.34 GB |
| 组件存储（WinSxS）/ 驱动仓库 | `$WinSxs$`、`$DriverStore\FileRepository$` | 2 项 / 744 MB |
| .NET 本机映像 | `C:\Windows\assembly\NativeImages_*` | 3,415 项 / 5.4 GB |
| 浏览器缓存/痕迹 | Chrome / Edge / 360 / QQ / 搜狗等 | 5,655+ 项 |
| 软件缓存与日志 | 豆包 Cache、飞书 `sdk_storage\log`、WPS cache/addons、Steam htmlcache、YY 日志、百度网盘日志、D3DSCache、OneDrive 日志、QQ `dynamic_package` | 合计 6 GB+ |
| 最近使用痕迹 | `%APPDATA%\Microsoft\Windows\Recent\*.automaticDestinations-ms` | 218 项 |

同时也确认了它**会**把 `pagefile.sys`、`WinSxS`、`DriverStore\FileRepository`、
`.NET NativeImages` 列为可清理项——这些属于高风险操作，本平台实现**不照搬**，只做体积报告。

## 本平台落地（独立实现）

见 `docs/prd/modules/08-os-automation.md` 的「2026-10-19 C 盘清理内化」小节与
`api/scripts/os_cleanup.py`：白名单根目录 + 时间阈值 + 用户产物扩展名保护名单 +
链接跳过 + 占用中跳过 + 体积按磁盘实际占用统计；`os_disk_cleanup` 工具
（`list`/`scan` 只读免确认，`clean` 永久删除逐次确认）。

**未照搬的部分及原因**：

| 极智行为 | 本平台处置 | 原因 |
|---|---|---|
| 清理 `pagefile.sys` / `hiberfil.sys` | 只报告 | 涉及虚拟内存与休眠配置，应走系统设置 |
| 清理 `WinSxS` / `DriverStore` | 只报告 | 直接删除会破坏组件存储与驱动，需 DISM |
| 清理 `.NET NativeImages` | 只报告 | 删除后需重新编译，可能影响程序启动 |
| 清理 `Windows\assembly`、系统 IME 组件 | 不做 | 高风险、收益低 |
| 用 `kill_process_names` 强杀浏览器进程后清理 | 不做 | 平台侧不做静默杀进程；占用中文件跳过 |
