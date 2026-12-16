# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec：Yujianwo 桌面单一 worker exe（os/browser/computer/wake 四服务）
# 用法：
#   cd api/scripts/pyinstaller && pyinstaller --clean --noconfirm worker.spec
# 产出：dist/yujianwo-worker.exe
#
# 进程命名（2026-10-21）：exe 的版本资源必须写入，否则任务管理器只能看到
# 文件名 yujianwo-worker.exe。写入后 FileDescription="小钰 · 本机能力服务"、
# ProductName="钰见我" —— 主程序 钰见我.exe 与本机能力服务在任务管理器里一眼可分。
#
# 注意（2026-12-13）：--onefile 在 Windows 上每个服务会显示两条同名进程
# （bootloader 父进程 + 实际 Python 子进程，4 个服务共 8 条），这是 PyInstaller
# 的正常行为，不是重复实例/僵尸进程。若要降到 4 条，需改 --onedir + COLLECT，
# 并同步 desktop/package.json 的 extraResources（安装目录会变大）。
#
# 说明：
# - worker_super 只 import 各 worker 模块，第三方依赖在各 worker 内部延迟 import；
#   computer worker 的 pyautogui/Pillow 已显式打包（见下 collect_all），使桌面端
#   安装包开箱即可真正操作鼠标/键盘/截屏，无需用户额外装 Python 依赖。
# - browser worker 的 playwright（含 driver/ 下的 Node 二进制与 package/）已通过
#   collect_all 打包进本 exe（2026-11-21 修：此前未打包，冻结后 playwright 把
#   driver 解析到 _MEI 临时目录，报 "Executable doesn't exist at
#   ...\_MEIxxxx\playwright\driver\package"，本机浏览器能力整体不可用）。
# - Chromium 浏览器二进制不打包：playwright 默认从用户目录
#   %LOCALAPPDATA%\ms-playwright 读取（`playwright install chromium` 的标准位置）。
# - 仍未打包：wake 的 openwakeword 及其模型；执行到该能力时 worker 返回清晰的
#   依赖缺失错误（worker 已内置处理）。

import json
import os

from PyInstaller.utils.hooks import collect_all  # noqa: E402
from PyInstaller.utils.win32.versioninfo import (  # noqa: E402
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

# 版本与图标都以 desktop/package.json、desktop/assets 为单一来源，避免 worker
# 版本号与安装包漂移（仓库根 = api/scripts/pyinstaller/../../..）。
_SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
_REPO_ROOT = os.path.abspath(os.path.join(_SPEC_DIR, '..', '..', '..'))
with open(os.path.join(_REPO_ROOT, 'desktop', 'package.json'), encoding='utf-8') as _fh:
    _APP_VERSION = json.load(_fh)['version']
_VERSION_PARTS = tuple(int(part) for part in _APP_VERSION.split('.'))
_VERSION4 = (_VERSION_PARTS + (0, 0, 0, 0))[:4]
_ICON_PATH = os.path.join(_REPO_ROOT, 'desktop', 'assets', 'icon.ico')

version = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=_VERSION4,
        prodvers=_VERSION4,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    '080404B0',
                    [
                        StringStruct('CompanyName', '钰见我'),
                        StringStruct('FileDescription', '小钰 · 本机能力服务'),
                        StringStruct('FileVersion', _APP_VERSION),
                        StringStruct('InternalName', 'yujianwo-worker'),
                        StringStruct('LegalCopyright', 'Copyright © 2026 钰见我'),
                        StringStruct('OriginalFilename', 'yujianwo-worker.exe'),
                        StringStruct('ProductName', '钰见我'),
                        StringStruct('ProductVersion', _APP_VERSION),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct('Translation', [2052, 1200])]),
    ],
)

# pyautogui 全家桶延迟 import，PyInstaller 静态分析扫不到，需显式收集。
_computer_datas = []
_computer_binaries = []
_computer_hiddenimports = []
# 唤醒词引擎依赖（可选：构建环境未安装时跳过，不影响其它 worker）。
# vosk 内含原生库（libvosk），必须进 binaries；中文模型不随包。
# sherpa-onnx（唤醒 KWS + 声纹）与 onnxruntime 都含原生库，必须 collect_all
for _pkg in ('sherpa_onnx', 'onnxruntime', 'vosk', 'sounddevice', 'numpy'):
    try:
        _d, _b, _h = collect_all(_pkg)
    except Exception:
        continue
    _computer_datas += _d
    _computer_binaries += _b
    _computer_hiddenimports += _h
for _pkg in (
    'pyautogui',
    'pyscreeze',
    'pymsgbox',
    'pytweening',
    'pygetwindow',
    'pyrect',
    'mouseinfo',
    'pyperclip',
    'PIL',
    # os worker /system 端点（进程列表/终止）延迟 import 的进程库
    'psutil',
    # browser worker：playwright 的 driver/（node.exe + package/）是子进程形态，
    # 不进 datas 就会在冻结环境中解析到 _MEI 临时目录（历史断链，见文件头说明）
    'playwright',
):
    _d, _b, _h = collect_all(_pkg)
    _computer_datas += _d
    _computer_binaries += _b
    _computer_hiddenimports += _h
# UI 快速路径（ui_fast_path 延迟 import，可选）：UIA 树 + uiautomation 的 bin/UIAutomationClient*.dll。
# 构建环境未安装时跳过（不阻断打包），运行时 ui_* 返回结构化错误 uia_unavailable。
for _pkg in ('uiautomation', 'comtypes'):
    try:
        _d, _b, _h = collect_all(_pkg)
    except Exception:
        continue
    _computer_datas += _d
    _computer_binaries += _b
    _computer_hiddenimports += _h
# pywin32 模块（uiautomation 依赖；构建环境未安装时跳过，运行时返回 uia_unavailable）
try:
    import importlib.util as _spec_importlib_util

    if _spec_importlib_util.find_spec('win32gui') is not None:
        _computer_hiddenimports += [
            'win32gui', 'win32process', 'win32api', 'win32con', 'win32com', 'win32com.client', 'pythoncom', 'pywintypes',
        ]
except Exception:
    pass

a = Analysis(
    ['../worker_super.py'],
    pathex=['../..'],
    binaries=_computer_binaries,
    datas=_computer_datas,
    hiddenimports=[
        'scripts.os_automation_worker',
        # C 盘清理引擎：被 os worker /cleanup 端点延迟导入，静态分析可能扫不到
        'scripts.os_cleanup',
        # 软件搬家引擎（/mover 端点）与磁盘整理引擎（/defrag 端点）
        'scripts.os_app_mover',
        'scripts.os_disk_defrag',
        'scripts.browser_automation_worker',
        'scripts.computer_control_worker',
        # 本机 UI 快速路径（UIA 缓存/快速执行/变化门控）：被 computer worker 延迟导入
        'scripts.ui_fast_path',
        # 本机渲染 worker：作为 render 子命令被 worker_super 动态导入
        'scripts.render_worker',
        # cua-driver 后端客户端：computer worker 探测 daemon 后按其路由到后台控制
        'scripts.cua_driver_client',
        'scripts.wake_word_worker',
        *_computer_hiddenimports,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='yujianwo-worker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_ICON_PATH if os.path.exists(_ICON_PATH) else None,
    version=version,
)
