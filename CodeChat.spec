# -*- mode: python ; coding: utf-8 -*-
import sys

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
    hiddenimports += ["webview.platforms.qt", "qtpy", "PyQt6"]

a = Analysis(
    ["codechat_app.py"],
    pathex=[],
    binaries=[],
    datas=[("templates", "templates"), ("static", "static")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
