#!/usr/bin/env bash
# Build an unsigned Apple Silicon ClipQR.app and .dmg. Notarization waits until
# the Mac checklist has been tried on a real Mac.
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
version="${1:-0.0.0}"
cd "$root"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Mac packaging must run on macOS. Current system: $(uname -s)" >&2
  exit 2
fi
if [[ "$(uname -m)" != "arm64" ]]; then
  echo "The first Mac build targets Apple Silicon (arm64)." >&2
  exit 2
fi
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Version must be numeric X.Y.Z without a leading v." >&2
  exit 2
fi

dist="$root/dist"
stage="$root/build/macos/stage"
mkdir -p "$dist" "$stage"
cp "$root/clipqr" "$stage/clipqr_module.py"
swiftc -O \
  -framework AppKit \
  -framework SwiftUI \
  -framework UniformTypeIdentifiers \
  "$root/packaging/macos/ClipQRMacUI/"*.swift \
  -o "$stage/ClipQRMacUI"

python3 - <<'PY'
from pathlib import Path
from clipqr_tray import icon_image

iconset = Path("packaging/macos/ClipQR.iconset")
iconset.mkdir(parents=True, exist_ok=True)
sizes = (16, 32, 64, 128, 256, 512)
for size in sizes:
    icon_image(size=size, light_taskbar=True, active=False).save(iconset / f"icon_{size}x{size}.png")
    if size < 512:
        icon_image(size=size * 2, light_taskbar=True, active=False).save(
            iconset / f"icon_{size}x{size}@2x.png")
PY
iconutil -c icns packaging/macos/ClipQR.iconset -o packaging/macos/clipqr.icns

python3 -m PyInstaller --noconfirm --clean \
  --distpath "$dist" \
  --workpath "$root/build/macos/pyinstaller" \
  "$root/packaging/macos/clipqr.spec"

app="$dist/ClipQR.app"
if [[ ! -d "$app" ]]; then
  echo "PyInstaller did not produce $app" >&2
  exit 1
fi

"$app/Contents/MacOS/ClipQR" --smoke-test

dmg="$dist/ClipQR-${version}-arm64.dmg"
rm -f "$dmg"
hdiutil create -volname "ClipQR" -srcfolder "$app" -ov -format UDZO "$dmg"
echo "Build output: $app"
echo "$dmg"
