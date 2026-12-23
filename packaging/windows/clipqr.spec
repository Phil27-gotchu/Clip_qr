# PyInstaller onedir build. build.ps1 stages the extensionless CLI module as
# clipqr_module.py so Analysis can inspect its imports and stdlib dependencies.
from pathlib import Path

root = Path(SPECPATH).resolve().parents[1]
stage = root / "build" / "windows" / "stage"
icon = root / "packaging" / "windows" / "clipqr.ico"

a = Analysis(
    [str(root / "clipqr_tray.py")],
    pathex=[str(root), str(stage)],
    binaries=[],
    datas=[
        (str(root / "clipqr"), "."),
        (str(root / "LICENSE"), "."),
        (str(root / "resources" / "windows"), "resources/windows"),
    ],
    hiddenimports=["clipqr_module", "tkinter", "pystray", "pystray._win32", "PIL.Image"],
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
