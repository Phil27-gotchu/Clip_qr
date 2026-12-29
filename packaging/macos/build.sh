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

# Ad-hoc sign all Mach-O binaries inside ClipQR.app so Apple Silicon macOS
# allows launching from /Applications after the .dmg is ejected.
codesign --force --deep --sign - "$app"

"$app/Contents/MacOS/ClipQR" --smoke-test

dmg="$dist/ClipQR-${version}-arm64.dmg"
dmg_rw="$root/build/macos/ClipQR-${version}-rw.dmg"
dmg_stage="$root/build/macos/dmg_stage"
rm -rf "$dmg_stage" "$dmg_rw" "$dmg"
mkdir -p "$dmg_stage/.background"
cp -R "$app" "$dmg_stage/ClipQR.app"
ln -s /Applications "$dmg_stage/Applications"

python3 - "$dmg_stage/.background/background.png" <<'PY'
import sys
from PIL import Image, ImageDraw

w, h = 540, 320
img = Image.new("RGB", (w, h), "#f4f6fa")
draw = ImageDraw.Draw(img)

# Right-pointing arrow centered between ClipQR.app (x=145) and Applications (x=395)
cx, cy = 270, 150
shaft_color = "#7c8596"
draw.rounded_rectangle((cx - 26, cy - 4, cx + 10, cy + 4), radius=4, fill=shaft_color)
draw.polygon([(cx + 6, cy - 14), (cx + 28, cy), (cx + 6, cy + 14)], fill=shaft_color)

img.save(sys.argv[1], "PNG")
PY

hdiutil create -volname "ClipQR" -srcfolder "$dmg_stage" -ov -format UDRW "$dmg_rw"

# Apply clean Finder drag-and-drop layout when a GUI session is available;
# fall back gracefully in headless CI without failing the build.
if attach_out="$(hdiutil attach -readwrite -noverify -noautoopen "$dmg_rw" 2>/dev/null)"; then
  mount_dir="$(echo "$attach_out" | awk -F'\t' '/\/Volumes\// {print $NF; exit}')"
  if [[ -n "$mount_dir" && -d "$mount_dir" ]]; then
    dmg_name="$(basename "$mount_dir")"
    osascript >/dev/null 2>&1 <<OSA || true
tell application "Finder"
  tell disk "$dmg_name"
    open
    set current view of container window to icon view
    set toolbar visible of container window to false
    set statusbar visible of container window to false
    set bounds of container window to {200, 120, 740, 440}
    set viewOptions to the icon view options of container window
    set arrangement of viewOptions to not arranged
    set icon size of viewOptions to 112
    set background picture of viewOptions to file ".background:background.png"
    set position of item "ClipQR.app" of container window to {145, 155}
    set position of item "Applications" of container window to {395, 155}
    update without registering applications
    delay 2
    close
  end tell
end tell
OSA
    sync
    hdiutil detach "$mount_dir" -quiet || hdiutil detach "$mount_dir" -force -quiet || true
  fi
fi

hdiutil convert "$dmg_rw" -format UDZO -imagekey zlib-level=9 -o "$dmg"
rm -rf "$dmg_stage" "$dmg_rw"
echo "Build output: $app"
echo "$dmg"
