# PyInstaller onedir build. build.ps1 stages the extensionless CLI module as
# clipqr_module.py so Analysis can inspect its imports and stdlib dependencies.
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).resolve().parents[1]
stage = root / "build" / "windows" / "stage"
icon = root / "packaging" / "windows" / "clipqr.ico"
receive_imports = collect_submodules("clipqr_receive")
webrtc_imports = collect_submodules("aiortc") + collect_submodules("aioice")
native_rtc = root / "clipqr_receive" / "bin" / "clipqr-rtc.exe"
extra_binaries = [(str(native_rtc), "clipqr_receive/bin")] if native_rtc.is_file() else []

a = Analysis(
    [str(root / "clipqr_tray.py")],
    pathex=[str(root), str(stage)],
    binaries=extra_binaries,
    datas=[
        (str(root / "clipqr"), "."),
        (str(root / "LICENSE"), "."),
        (str(root / "resources" / "windows"), "resources/windows"),
    ],
    hiddenimports=[
        "clipqr_module",
        "tkinter",
        "pystray",
        "pystray._win32",
        "PIL.Image",
        *receive_imports,
        *webrtc_imports,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(root / "tools" / "receive_package_hook.py")],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ClipQR",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(icon),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ClipQR",
)

# A separate one-file bootloader embeds the interpreter, Tk and all assets.
# The onedir executable alone cannot run outside the portable folder.
standalone = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ClipQR-Standalone",
    console=False,
    upx=False,
    icon=str(icon),
)
