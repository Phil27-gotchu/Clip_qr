"""Bundled, theme-tintable Windows UI glyphs."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PIL import Image


_ASSET_DIR = Path(__file__).resolve().parent / "resources" / "windows"


@lru_cache(maxsize=32)
def _source_alpha(name: str) -> Image.Image:
    if name not in {
        "qr", "close", "clipboard", "folder", "chevron",
        "link", "wifi", "back", "copy", "save",
    }:
        raise ValueError(f"Unknown ClipQR glyph: {name}")
    with Image.open(_ASSET_DIR / f"{name}.png") as image:
        return image.getchannel("A").copy()


@lru_cache(maxsize=96)
def _fitted_mask(name: str, size: int) -> Image.Image:
    """Cached, centered alpha mask; callers must treat it as read-only."""
    source = _source_alpha(name)
    scale = min(size / source.width, size / source.height)
    dimensions = (max(1, round(source.width * scale)),
                  max(1, round(source.height * scale)))
    alpha = source.resize(dimensions, Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    mask.paste(alpha, ((size - dimensions[0]) // 2,
                       (size - dimensions[1]) // 2))
    return mask


def glyph(name: str, size: int, color: str) -> Image.Image:
    """Return a centered, aspect-preserving, theme-tinted RGBA glyph."""
    size = int(size)
    if size <= 0:
        raise ValueError("size must be positive")
    color = color.lstrip("#")
    if len(color) not in (6, 8):
        raise ValueError("color must be #RRGGBB or #RRGGBBAA")
    try:
        rgba = tuple(int(color[i:i + 2], 16) for i in range(0, len(color), 2))
    except ValueError as exc:
        raise ValueError("color must be #RRGGBB or #RRGGBBAA") from exc
    if len(rgba) == 3:
        rgba += (255,)

    result = Image.new("RGBA", (size, size), rgba)
    mask = _fitted_mask(name, size)
    if rgba[3] == 255:
        result.putalpha(mask)
    else:
        result.putalpha(mask.point(lambda value: value * rgba[3] // 255))
    return result
