# -*- mode: python ; coding: utf-8 -*-
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

LOCAL_ONLY = os.environ.get("CODECHAT_LOCAL_ONLY", "").strip() in ("1", "true", "True")

hiddenimports = [
    "openai",
    "pypdf",
    "pytz",
    "dotenv",
    "colorama",
    "flask",
    "jinja2",
    "werkzeug",
    "requests",
    "webview",
    "bottle",
    "proxy_tools",
    "paths",
    "policy",
    "netguard",
    "registry",
    "sandbox",
    "permissions",
    "mcp_client",
    "skills",
    "instructions",
    "web_tools",
    "local_models",
    "security",
    "harness_guard",
    "session_memory",
    "subagents",
    "media_prep",
    "patches",
    "thinking",
    "watcher",
    "runtime_control",
    "settings_store",
    "database",
    "harness_db",
    "attachments",
    "media",
    "tokens",
    "context_budget",
    "tools",
    "terminal",
    "agent",
    "app",
    "cursor_gateway",
    "launcher",
    "desktop",
    "codechat_app",
    "picker",
    "source_roots",
    "workspace_recents",
    "slot_status",
]
datas = [
    ("templates", "templates"),
    ("static", "static"),
    ("mcp_presets.json", "."),
    ("static/token.js", "static"),
]
binaries = []
excludes = []

if LOCAL_ONLY:
    # app.py imports web_tools and mcp_client; those first-party modules stay.
    # Connected third-party packages are omitted from a local-only freeze.
    excludes += ["mcp", "trafilatura"]
    hiddenimports = [name for name in hiddenimports if name not in {"mcp", "trafilatura"}]
    marker = "local_only.marker"
    if os.path.isfile(marker):
        datas.append((marker, "."))
else:
    for package in ("mcp", "trafilatura"):
        try:
            pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
        except Exception:
            pkg_datas, pkg_binaries, pkg_hidden = [], [], []
            try:
                pkg_hidden = collect_submodules(package)
                pkg_datas = collect_data_files(package)
            except Exception:
                pkg_hidden = [package]
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hidden
    hiddenimports += [
        "mcp",
        "mcp.client.streamable_http",
        "mcp.shared._httpx_utils",
        "trafilatura",
    ]

icon = ["static/codechat-icon.png"]
if sys.platform == "win32":
    hiddenimports += [
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "clr",
        "pythonnet",
        "clr_loader",
    ]
    icon = ["static/codechat.ico"]
elif sys.platform == "darwin":
    hiddenimports += ["webview.platforms.cocoa"]
else:
    hiddenimports += [
        "webview.platforms.qt",
        "webview.platforms.gtk",
        "qtpy",
        "PyQt6",
    ]

a = Analysis(
    ["codechat_app.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CodeChat",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

if sys.platform == "darwin":
    app = BUNDLE(
        exe,
        name="CodeChat.app",
        icon=icon[0],
        bundle_identifier="local.codechat.app",
        info_plist={
            "CFBundleName": "CodeChat",
            "CFBundleDisplayName": "CodeChat",
            "NSHighResolutionCapable": True,
        },
    )
