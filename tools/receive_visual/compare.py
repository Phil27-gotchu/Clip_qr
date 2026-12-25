"""Compare receive screenshots and geometry with the Figma reference.

The Figma measurement input uses the same schema as the capture JSON:
``{width, height, nodes}``. With --reference-images, also create side-by-side
PNG comparisons and measure pixel differences without resizing either image.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "build" / "receive-visual"
DEFAULT_FIGMA = Path(__file__).with_name("figma.json")

# From docs/receive-design.md: Windows coordinates within the mock desktop.
WINDOWS_PANELS = (
    (121, 136, 300, 276), (121, 184, 300, 228), (121, 15, 300, 397),
    (121, 76, 300, 336), (121, 97, 300, 315), (121, 84, 300, 328),
    (121, 18, 300, 394), (121, 9, 300, 403), (121, 157, 300, 255),
    (121, 173, 300, 239), (160, 246, 221, 166), (121, 210, 300, 202),
)
PHONE_PAGE_Y = 122
PHONE_PAGE_HEIGHT = 686

# These are intentionally explicit and narrow. Every excluded node is retained
# in the machine-readable ``ignored`` output with its category and reason.
DYNAMIC_PATTERNS = (
    ("filename", re.compile(
        r"(?i)(?:[\w .()-]+\.(?:pdf|mov|mp4|jpe?g|png|gif|webp|txt|zip))")),
    ("device", re.compile(r"(?i)\b(?:iphone|ipad|android|pixel|galaxy)\b")),
    ("time", re.compile(
        r"(?i)\b(?:\d{1,2}:\d{2}(?::\d{2})?|\d+\s*(?:seconds?|minutes?|hours?)"
        r"|expires?\s+in)\b")),
)


def category(text: str) -> str | None:
    for name, pattern in DYNAMIC_PATTERNS:
        if pattern.search(text):
            return name
    return None


def load(path: Path) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{path}: duplicate JSON key {key!r}")
            result[key] = value
        return result

    with path.open(encoding="utf-8") as source:
        data = json.load(source, object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise TypeError(f"{path}: expected an object keyed by frame id")
    return data


def nodes(frame: dict[str, Any], key: str, side: str) -> list[dict[str, Any]]:
    result = frame.get("nodes")
    if not isinstance(result, list):
        raise TypeError(f"{key} ({side}): nodes must be a list")
    for index, node in enumerate(result):
        if not isinstance(node, dict) or not isinstance(node.get("text"), str):
            raise TypeError(f"{key} ({side}): node {index} needs string text")
        for field in ("x", "y", "w", "h"):
            if not isinstance(node.get(field), (int, float)):
                raise TypeError(f"{key} ({side}): node {index} needs numeric {field}")
        if "size" in node and not isinstance(node["size"], (int, float)):
            raise TypeError(f"{key} ({side}): node {index} size must be numeric")
    return result


def frame_report(key: str, actual: dict[str, Any], reference: dict[str, Any],
                 ignored: list[dict[str, Any]], *, crop_phone: bool = False) -> dict[str, Any]:
    chrome = float(reference.get("chromeHeight", 0))
    aw, ah = actual.get("width"), actual.get("height")
    fw, fh = reference.get("width"), reference.get("height")
    if not all(isinstance(v, (int, float)) for v in (aw, ah, fw, fh, chrome)):
        raise TypeError(f"{key}: width, height, and chromeHeight must be numeric")
    actual_nodes = nodes(actual, key, "actual")
    figma_nodes = nodes(reference, key, "figma")
    if crop_phone:
        page_nodes = []
        for node in figma_nodes:
            if PHONE_PAGE_Y <= node["y"] < PHONE_PAGE_Y + PHONE_PAGE_HEIGHT:
                page_nodes.append({**node, "y": node["y"] - PHONE_PAGE_Y})
            else:
                ignored.append({"frame": key, "side": "figma", "category": "mock",
                                "text": node["text"], "reason": "outside the app viewport"})
        figma_nodes = page_nodes
        fh, chrome = PHONE_PAGE_HEIGHT, 0

    def partition(items: list[dict[str, Any]], side: str):
        static: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
        for node in items:
            kind = category(node["text"])
            if kind:
                ignored.append({"frame": key, "side": side, "category": kind,
                                "text": node["text"], "reason": "variable content"})
            else:
                static[node["text"]].append(node)
        return static

    left, right = partition(actual_nodes, "actual"), partition(figma_nodes, "figma")
    matches, positions, fonts = [], [], []
    missing, extra = [], []
    for text in sorted(left.keys() | right.keys()):
        while left[text] and right[text]:
            a, f = left[text].popleft(), right[text].popleft()
            dy = a["y"] - (f["y"] - chrome)
            dx = a["x"] - f["x"]
            matches.append(text)
            positions.append({"text": text, "dx": round(dx, 2), "dy": round(dy, 2),
                              "distance": round((dx * dx + dy * dy) ** 0.5, 2)})
            if "size" in a and "size" in f:
                fonts.append({"text": text, "actual": a["size"], "figma": f["size"],
                              "delta": round(a["size"] - f["size"], 2)})
        missing.extend({"text": text, "side": "figma"} for _ in left[text])
        extra.extend({"text": text, "side": "actual"} for _ in right[text])

    mismatches = sorted(positions, key=lambda item: item["distance"], reverse=True)[:5]
    viewport = {"actual": {"width": aw, "height": ah},
                "figma_content": {"width": fw, "height": fh - chrome},
                "delta": {"width": round(aw - fw, 2),
                          "height": round(ah - (fh - chrome), 2)},
                "figma_chrome_height": chrome}
    return {
        "viewport": viewport,
        "match_count": len(matches),
        "missing_from_actual": missing,
        "extra_in_actual": extra,
        "font_deviation": {
            "count": len(fonts),
            "unmeasured_matches": len(matches) - len(fonts),
            "mean_abs": round(sum(abs(item["delta"]) for item in fonts) / len(fonts), 2)
            if fonts else None,
            "max_abs": round(max((abs(item["delta"]) for item in fonts), default=0), 2)
            if fonts else None,
            "by_text": fonts,
        },
        "position_deviation": {
            "count": len(positions),
            "mean_distance": round(sum(item["distance"] for item in positions) /
                                   len(positions), 2) if positions else None,
            "by_text": positions,
        },
        "top_position_mismatches": mismatches,
        "uncompared": {
            "native_chrome_or_mock": actual.get("uncompared", []),
            "figma_native_chrome": reference.get("uncompared", []),
        },
    }


def screenshot_report(key: str, actual_path: Path, reference_path: Path,
                      pair_path: Path) -> dict[str, Any]:
    from PIL import Image, ImageChops, ImageDraw

    with Image.open(actual_path) as image:
        actual = image.convert("RGB")
    with Image.open(reference_path) as image:
        reference = image.convert("RGB")
    if key.startswith("windows-"):
        if reference.size != (438, 525):
            raise ValueError(f"{key}: expected the Figma desktop frame at 438×525")
        x, y, width, height = WINDOWS_PANELS[int(key[-2:]) - 1]
        y += 59  # Figma caption and desktop offset
    else:
        if reference.size != (390, 829):
            raise ValueError(f"{key}: expected the Figma phone frame at 390×829")
        x, y, width, height = 0, PHONE_PAGE_Y, 390, PHONE_PAGE_HEIGHT
    reference = reference.crop((x, y, x + width, y + height))
    overlap_width = min(actual.width, reference.width)
    overlap_height = min(actual.height, reference.height)
    overlap = (0, 0, overlap_width, overlap_height)
    difference = ImageChops.difference(reference.crop(overlap), actual.crop(overlap))
    red, green, blue = difference.split()
    matching_pixels = ImageChops.lighter(ImageChops.lighter(red, green), blue).histogram()[0]
    changed = overlap_width * overlap_height - matching_pixels

    gap, heading = 12, 28
    right = reference.width + gap
    pair = Image.new("RGB", (right + actual.width, heading + max(reference.height, actual.height)), "#e7ebf0")
    pair.paste(reference, (0, heading))
    pair.paste(actual, (right, heading))
    labels = ImageDraw.Draw(pair)
    labels.text((8, 8), "Figma app region", fill="#172234")
    labels.text((right + 8, 8), "Current capture", fill="#172234")
    pair_path.parent.mkdir(parents=True, exist_ok=True)
    pair.save(pair_path)
    return {
        "actual_size": actual.size,
        "reference_size": reference.size,
        "changed_overlap_pixels": changed,
        "overlap_pixels": overlap_width * overlap_height,
        "pixel_identical": actual.size == reference.size and changed == 0,
        "side_by_side": str(pair_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", type=Path, default=DEFAULT_DIR / "windows.json")
    parser.add_argument("--phone", type=Path, default=DEFAULT_DIR / "phone.json")
    parser.add_argument("--tray", type=Path, default=DEFAULT_DIR / "tray.json")
    parser.add_argument("--figma", type=Path, default=DEFAULT_FIGMA)
    parser.add_argument("--reference-images", type=Path,
                        help="directory containing the 20 original Figma PNG exports")
    parser.add_argument("--output", type=Path, default=DEFAULT_DIR / "comparison.json")
    args = parser.parse_args()
    try:
        windows, phone = load(args.windows), load(args.phone)
        overlap = set(windows) & set(phone)
        if overlap:
            raise ValueError(f"duplicate actual frame coverage: {sorted(overlap)}")
        actual = {**windows, **phone}
        tray_used = False
        if args.tray.exists():
            tray = load(args.tray)
            overlap = set(actual) & set(tray)
            # A native tray capture deliberately replaces the windows-11 mock.
            invalid_overlap = overlap - {"windows-11"}
            if invalid_overlap:
                raise ValueError(
                    f"duplicate actual frame coverage (tray): {sorted(invalid_overlap)}")
            actual.update(tray)
            tray_used = True
        figma = load(args.figma)
        expected = ({f"windows-{index:02d}" for index in range(1, 13)} |
                    {f"phone-{index:02d}" for index in range(1, 9)})
        missing_actual = sorted(expected - set(actual))
        missing_figma = sorted(expected - set(figma))
        extra_figma = sorted(set(figma) - expected)
        if missing_actual or missing_figma or extra_figma:
            raise ValueError(
                "frame coverage mismatch: "
                f"missing actual={missing_actual}; missing Figma={missing_figma}; "
                f"unexpected Figma={extra_figma}")
        ignored: list[dict[str, Any]] = []
        frames = {}
        for key in sorted(actual):
            frames[key] = frame_report(
                key, actual[key], figma[key], ignored,
                crop_phone=bool(args.reference_images and key.startswith("phone-")),
            )
            if args.reference_images:
                if key == "windows-11" and tray_used:
                    capture = args.tray.with_suffix(".png")
                else:
                    directory = args.windows.parent if key in windows else args.phone.parent
                    capture = directory / f"{key}.png"
                frames[key]["pixels"] = screenshot_report(
                    key, capture, args.reference_images / f"{key}.png",
                    args.output.parent / "pairs" / f"{key}.png",
                )
        report = {
            "scope": ("geometry and raw pixels; dynamic content, theme and font may differ"
                      if args.reference_images else
                      "text and geometry only; does not establish pixel parity"),
            "coverage": {"windows": 12, "phone": 8, "native_tray_file_used": tray_used},
            "frames": frames,
            "ignored": ignored,
        }
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
        print(f"compare: {error}", file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
    largest_viewport = max(
        ((key, max(abs(value) for value in item["viewport"]["delta"].values()))
         for key, item in frames.items()),
        key=lambda pair: pair[1],
        default=(None, 0),
    )
    largest_position = max(
        ((key, mismatch) for key, item in frames.items()
         for mismatch in item["top_position_mismatches"]),
        key=lambda pair: pair[1]["distance"],
        default=(None, None),
    )
    print(f"Compared {len(frames)} frames (12 Windows, 8 phone); "
          f"native tray file used: {tray_used}.")
    print(f"Largest viewport delta: {largest_viewport[0]} "
          f"{largest_viewport[1]:g}px.")
    if largest_position[1]:
        print(f"Largest matched-label position delta: {largest_position[0]} "
              f"{largest_position[1]['text']!r} "
              f"{largest_position[1]['distance']:g}px.")
    if args.reference_images:
        exact = sum(frame["pixels"]["pixel_identical"] for frame in frames.values())
        print(f"Exact crop matches: {exact}/{len(frames)}. Side-by-side PNGs: {args.output.parent / 'pairs'}.")
    print(f"Machine-readable report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
