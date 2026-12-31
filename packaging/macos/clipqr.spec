# PyInstaller .app build for the Mac menu-bar ClipQR panel.
from pathlib import Path

root = Path(SPECPATH).resolve().parents[1]
stage = root / "build" / "macos" / "stage"
icon = root / "packaging" / "macos" / "clipqr.icns"

a = Analysis(
    [str(root / "clipqr_tray.py")],
    pathex=[str(root), str(stage)],
    binaries=[],
    datas=[
        (str(root / "clipqr"), "."),
        (str(root / "clipqr_mac_bridge.py"), "."),
        (str(stage / "ClipQRMacUI"), "."),
        (str(root / "LICENSE"), "."),
        (str(root / "resources" / "windows"), "resources/windows"),
    ],
    hiddenimports=[
        "clipqr_module", "clipqr_gui", "clipqr_qr", "clipqr_wifi", "clipqr_style",
        "clipqr_assets", "clipqr_lan", "clipqr_mac_ui", "tkinter", "pystray", "pystray._darwin",
        "PIL.Image", "AppKit",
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
    [],
    exclude_binaries=True,
    name="ClipQR",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(icon) if icon.exists() else None,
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
app = BUNDLE(
    coll,
    name="ClipQR.app",
    icon=str(icon) if icon.exists() else None,
    bundle_identifier="dev.clipqr.ClipQR",
    info_plist={
        "CFBundleName": "ClipQR",
        "CFBundleDisplayName": "ClipQR",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
        "NSLocationWhenInUseUsageDescription": "ClipQR uses Location access only to read the current Wi-Fi network name so you can share it as a QR code.",
    },
)
