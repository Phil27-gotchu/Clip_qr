"""Strict filename and content checks for files received by ClipQR."""

from __future__ import annotations

import logging
import os
import re
import stat
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO

from .debug import trace

_LOG = logging.getLogger(__name__)

_EXTENSIONS = frozenset(
    {
        "jpg", "jpeg", "png", "heic", "heif", "webp",
        "gif", "avif", "bmp", "tif", "tiff",
        "mp4", "mov", "webm", "mkv", "m4v", "3gp",
        "mp3", "wav", "m4a", "flac", "aac", "ogg", "opus",
        "pdf", "docx", "xlsx", "pptx", "txt", "csv", "md", "json", "rtf",
    }
)
_ACTIVE_SUFFIXES = frozenset(
    {
        "ade", "adp", "app", "bat", "chm", "cmd", "com", "cpl", "dll",
        "exe", "hta", "inf", "ins", "iso", "isp", "js", "jse", "lnk",
        "msi", "msp", "mst", "pif", "ps1", "reg", "scr", "sct",
        "shb", "sys", "url", "vbe", "vbs", "wsf", "wsh", "html", "htm",
        "svg", "xml", "zip", "rar", "7z", "gz", "tar",
    }
)
_DEVICE_RE = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.IGNORECASE
)
_BIDI = frozenset(
    {
        "\u061c", "\u200e", "\u200f", "\u202a", "\u202b", "\u202c",
        "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069",
    }
)
_MAX_NAME = 180
_MAX_ZIP_MEMBERS = 4096
_MAX_ZIP_DIRECTORY = 8 * 1024 * 1024
_MAX_OOXML_EXPANDED = 256 * 1024 * 1024
_OOXML_CONTENT_TYPES = {
    "docx": b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "xlsx": b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    "pptx": b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}


def validate_name(name: str) -> str:
    """Return an unchanged safe basename; reject paths and ambiguous names."""
    if not isinstance(name, str) or not name or len(name) > _MAX_NAME:
        raise ValueError("Invalid filename.")
    if name in {".", ".."} or name[-1] in ". ":
        raise ValueError("Invalid filename.")
    if any(
        ord(ch) < 32
        or ord(ch) == 127
        or ch in '<>:"/\\|?*'
        or ch in _BIDI
        or 0xD800 <= ord(ch) <= 0xDFFF
        for ch in name
    ):
        raise ValueError("Invalid filename.")
    if _DEVICE_RE.match(name):
        raise ValueError("Invalid filename.")
    if name.startswith(".") or name.count(".") != 1:
        raise ValueError("Invalid filename.")
    stem, suffix = name.rsplit(".", 1)
    if (
        not stem
        or stem[-1] in ". "
        or not suffix
        or suffix.casefold() not in _EXTENSIONS
    ):
        raise ValueError("Unsupported filename.")
    # Only one extension is permitted, even hidden behind an allowed suffix.
    if "." in stem or stem.casefold().rsplit(".", 1)[-1] in _ACTIVE_SUFFIXES:
        raise ValueError("Ambiguous filename.")
    return name


def _read_at(handle, offset: int, size: int) -> bytes:
    handle.seek(offset)
    return handle.read(size)


def _ooxml_check(source: Path | BinaryIO, extension: str) -> None:
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > _MAX_ZIP_MEMBERS:
                raise ValueError("Invalid document.")
            if sum(len(item.filename.encode("utf-8", "replace")) for item in entries) > _MAX_ZIP_DIRECTORY:
                raise ValueError("Invalid document.")
            names = {item.filename for item in entries}
            lower_names = {item.casefold() for item in names}
            if len(names) != len(entries):
                raise ValueError("Invalid document.")
            if any(
                item.is_dir()
                or item.flag_bits & 1
                or item.file_size < 0
                or item.file_size > _MAX_OOXML_EXPANDED
                or item.filename.startswith(("/", "\\"))
                or "\\" in item.filename
                or any(part in {"", ".", ".."} for part in item.filename.split("/"))
                for item in entries
            ):
                raise ValueError("Invalid document.")
            if sum(item.file_size for item in entries) > _MAX_OOXML_EXPANDED:
                raise ValueError("Invalid document.")
            required_parts = (
                {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
                if extension == "docx"
                else {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml"}
                if extension == "xlsx"
                else {"[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml"}
            )
            if not required_parts.issubset(names):
                raise ValueError("Invalid document.")
            if any(
                name in lower_names
                for name in ("word/vbaproject.bin", "xl/vbaproject.bin", "ppt/vbaproject.bin")
            ) or any(
                name.startswith(
                    (
                        "word/embeddings/", "xl/embeddings/", "ppt/embeddings/",
                        "word/activex/", "xl/activex/", "ppt/activex/", "customui/",
                    )
                )
                for name in lower_names
            ):
                raise ValueError("Invalid document.")
            if archive.getinfo("[Content_Types].xml").file_size > 1024 * 1024:
                raise ValueError("Invalid document.")
            content_types = archive.read("[Content_Types].xml")
            if _OOXML_CONTENT_TYPES[extension] not in content_types:
                raise ValueError("Invalid document.")
            if b"macroEnabled" in content_types or b"vbaProject" in content_types:
                raise ValueError("Invalid document.")
            for name in names:
                if name.casefold().endswith(".rels"):
                    if archive.getinfo(name).file_size > 2 * 1024 * 1024:
                        raise ValueError("Invalid document.")
                    data = archive.read(name)
                    lowered = data.lower()
                    if re.search(rb"targetmode\s*=\s*(['\"])external\1", lowered):
                        raise ValueError("Invalid document.")
                    if b"oleobject" in lowered or b"vbaproject" in lowered:
                        raise ValueError("Invalid document.")
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError, UnicodeError) as exc:
        raise ValueError("Invalid document.") from exc


def _check_text(source: BinaryIO, size: int) -> None:
    carry = b""
    scan = 0
    source.seek(0)
    while True:
        block = source.read(64 * 1024)
        if not block:
            break
        scan += len(block)
        sample = carry + block
        if b"\x00" in sample:
            raise ValueError("Invalid text file.")
        lowered = sample.lower()
        if any(token in lowered for token in (b"<!doctype html", b"<html", b"<script", b"<svg")):
            raise ValueError("Invalid text file.")
        carry = sample[-32:]
    if scan != size:
        raise ValueError("File changed during validation.")


_PDF_HEX_ESCAPE_RE = re.compile(rb"#([0-9a-fA-F]{2})")


def _decode_pdf_hex_names(sample: bytes) -> bytes:
    if b"#" not in sample:
        return sample
    return _PDF_HEX_ESCAPE_RE.sub(lambda m: bytes((int(m.group(1), 16),)), sample)


_PDF_ACTIVE_RE = re.compile(
    rb"/javascript|/js|/launch|/embeddedfile|/richmedia|/xfa|/openaction|/aa",
    re.IGNORECASE,
)
_PDF_FILTER_RE = re.compile(rb"/Filter\s*(?:\[([^\]]*)\]|(/[^\s<>\[\]/]+))", re.IGNORECASE)
_PDF_STREAM_KW_RE = re.compile(rb"stream\r?\n")
_PDF_OBJSTM_TYPE_RE = re.compile(rb"/Type\s*/ObjStm\b", re.IGNORECASE)
_PDF_OBJSTM_MAX_STREAMS = 1024
_PDF_OBJSTM_MAX_STREAM_BYTES = 4 * 1024 * 1024
_PDF_OBJSTM_MAX_TOTAL_BYTES = 16 * 1024 * 1024
_PDF_OBJSTM_RATIO_MIN_BYTES = 1 * 1024 * 1024
_PDF_OBJSTM_MAX_RATIO = 50


def _extract_preceding_dict(window: bytes) -> bytes | None:
    """Linearly extract the balanced PDF <<...>> dictionary ending near window end."""
    end = window.rfind(b">>")
    if end == -1:
        return None
    depth = 0
    pos = end + 1
    while pos >= 1:
        pair = window[pos - 1 : pos + 1]
        if pair == b">>":
            depth += 1
            pos -= 2
        elif pair == b"<<":
            depth -= 1
            if depth == 0:
                return window[pos - 1 : end + 2]
            pos -= 2
        else:
            pos -= 1
    return None


def _inspect_pdf_objstm(source: BinaryIO) -> None:
    source.seek(0)
    stream_count = 0
    total_inflated = 0
    carry = b""
    base_offset = 0
    scan_pos = 0
    while True:
        source.seek(scan_pos)
        block = source.read(64 * 1024)
        if not block:
            return
        buf = carry + block
        buf_start = scan_pos - len(carry)
        match = _PDF_STREAM_KW_RE.search(buf)
        if match is None:
            carry = buf[-4096:]
            scan_pos += len(block)
            continue
        dict_raw = _extract_preceding_dict(buf[: match.start()])
        stream_data_offset = buf_start + match.end()
        if dict_raw is None:
            advance = match.end()
            scan_pos = buf_start + advance
            carry = b""
            continue
        header = _decode_pdf_hex_names(dict_raw)
        if not _PDF_OBJSTM_TYPE_RE.search(header):
            scan_pos = stream_data_offset
            carry = b""
            continue
        stream_count += 1
        if stream_count > _PDF_OBJSTM_MAX_STREAMS:
            trace("validate", "rejected", reason="pdf_objstm_count", ext="pdf")
            raise ValueError(
                "This PDF contains too many compressed object streams and was rejected."
            )
        filter_match = _PDF_FILTER_RE.search(header)
        if filter_match is not None:
            raw_filter = (filter_match.group(1) or filter_match.group(2) or b"").strip()
            if raw_filter not in {b"/FlateDecode", b"/Fl"}:
                _LOG.warning(
                    "PDF /ObjStm uses an unsupported filter and was not inspected."
                )
                trace("validate", "pdf_uninspected", reason="unsupported_filter")
                scan_pos = stream_data_offset
                carry = b""
                continue
        else:
            scan_pos = stream_data_offset
            carry = b""
            continue
        # Stream compressed bytes directly from source until 'endstream'.
        source.seek(stream_data_offset)
        decompressor = zlib.decompressobj()
        stream_inflated = 0
        comp_len = 0
        active_carry = b""
        remaining_stream = _PDF_OBJSTM_MAX_STREAM_BYTES
        remaining_total = _PDF_OBJSTM_MAX_TOTAL_BYTES - total_inflated
        end_offset: int | None = None
        tail_carry = b""
        try:
            while True:
                raw_chunk = source.read(64 * 1024)
                if not raw_chunk:
                    trace("validate", "rejected", reason="pdf_objstm_malformed", ext="pdf")
                    raise ValueError(
                        "This PDF contains a corrupted compressed object stream and was rejected."
                    )
                combined_comp = tail_carry + raw_chunk
                end_idx = combined_comp.find(b"endstream")
                if end_idx != -1:
                    comp_piece = combined_comp[:end_idx].rstrip(b"\r\n")
                    end_offset = source.tell() - len(combined_comp) + end_idx + len(b"endstream")
                else:
                    if len(combined_comp) <= 16:
                        tail_carry = combined_comp
                        continue
                    comp_piece = combined_comp[:-16]
                    tail_carry = combined_comp[-16:]
                comp_len += len(comp_piece)
                in_buf = comp_piece
                while in_buf or decompressor.unconsumed_tail:
                    allowed = min(remaining_stream, remaining_total)
                    if allowed <= 0:
                        trace("validate", "rejected", reason="pdf_objstm_oversize", ext="pdf")
                        raise ValueError(
                            "This PDF contains an oversized compressed object stream and was rejected."
                        )
                    src_chunk = decompressor.unconsumed_tail or in_buf
                    in_buf = b""
                    out = decompressor.decompress(src_chunk, max_length=allowed + 1)
                    if len(out) > allowed:
                        trace("validate", "rejected", reason="pdf_objstm_oversize", ext="pdf")
                        raise ValueError(
                            "This PDF contains an oversized compressed object stream and was rejected."
                        )
                    stream_inflated += len(out)
                    total_inflated += len(out)
                    remaining_stream -= len(out)
                    remaining_total -= len(out)
                    if (
                        stream_inflated > _PDF_OBJSTM_RATIO_MIN_BYTES
                        and comp_len > 0
                        and stream_inflated / comp_len > _PDF_OBJSTM_MAX_RATIO
                    ):
                        trace("validate", "rejected", reason="pdf_objstm_ratio", ext="pdf")
                        raise ValueError(
                            "This PDF contains a suspiciously compressed object stream and was rejected."
                        )
                    check_buf = active_carry + out
                    if _PDF_ACTIVE_RE.search(_decode_pdf_hex_names(check_buf)):
                        trace("validate", "rejected", reason="pdf_active_content", ext="pdf")
                        raise ValueError("Active PDF content is not accepted.")
                    active_carry = check_buf[-64:]
                if end_idx != -1:
                    break
            flushed = decompressor.flush()
            if flushed:
                allowed = min(remaining_stream, remaining_total)
                if len(flushed) > allowed:
                    trace("validate", "rejected", reason="pdf_objstm_oversize", ext="pdf")
                    raise ValueError(
                        "This PDF contains an oversized compressed object stream and was rejected."
                    )
                stream_inflated += len(flushed)
                total_inflated += len(flushed)
                if _PDF_ACTIVE_RE.search(_decode_pdf_hex_names(active_carry + flushed)):
                    trace("validate", "rejected", reason="pdf_active_content", ext="pdf")
                    raise ValueError("Active PDF content is not accepted.")
        except zlib.error as exc:
            trace("validate", "rejected", reason="pdf_objstm_malformed", ext="pdf")
            raise ValueError(
                "This PDF contains a corrupted compressed object stream and was rejected."
            ) from exc
        scan_pos = end_offset if end_offset is not None else source.tell()
        carry = b""
        _ = base_offset


def _check_pdf(source: BinaryIO) -> None:
    carry = b""
    source.seek(0)
    has_objstm = False
    has_encrypt = False
    while True:
        block = source.read(64 * 1024)
        if not block:
            break
        raw = carry + block
        sample = _decode_pdf_hex_names(raw)
        lowered = sample.lower()
        if b"/objstm" in lowered:
            has_objstm = True
        if b"/encrypt" in lowered:
            has_encrypt = True
        if _PDF_ACTIVE_RE.search(sample):
            trace("validate", "rejected", reason="pdf_active_content", ext="pdf")
            raise ValueError("Active PDF content is not accepted.")
        carry = raw[-64:]
    if has_encrypt:
        _LOG.warning("PDF is encrypted; compressed object streams were not inspected.")
        trace("validate", "pdf_uninspected", reason="encrypted")
    if has_objstm:
        _inspect_pdf_objstm(source)


_RTF_DANGEROUS_FLDINST_RE = re.compile(
    rb"\\fldinst(?![a-z])[^}]{0,2048}\b(?:ddeauto|dde|includepicture|includetext|link)\b",
    re.DOTALL,
)


def _check_rtf(source: BinaryIO, size: int) -> None:
    head = _read_at(source, 0, 16)
    if not head.startswith(b"{\\rtf"):
        trace("validate", "rejected", reason="rtf_bad_header", ext="rtf", size=size)
        raise ValueError("File content does not match its filename.")
    carry = b""
    active = (
        b"\\object",
        b"\\objdata",
        b"\\objemb",
        b"\\objlink",
        b"\\objautlink",
        b"\\objclass",
        b"\\objocx",
        b"\\template",
    )
    source.seek(0)
    while True:
        block = source.read(64 * 1024)
        if not block:
            return
        sample = (carry + block).lower()
        if any(marker in sample for marker in active) or _RTF_DANGEROUS_FLDINST_RE.search(sample):
            trace("validate", "rejected", reason="rtf_active_content", ext="rtf", size=size)
            raise ValueError("Active RTF content is not accepted.")
        carry = sample[-2112:]


def validate_content(path: Path, name: str, handle: BinaryIO | None = None) -> None:
    """Check file type using bounded signatures and strict OOXML package rules."""
    safe_name = validate_name(name)
    extension = safe_name.rsplit(".", 1)[1].casefold()
    info = os.stat(path, follow_symlinks=False) if handle is None else os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
        raise ValueError("Invalid file.")
    if handle is None:
        with path.open("rb") as opened:
            return validate_content(path, name, opened)
    if extension in {"docx", "xlsx", "pptx"}:
        handle.seek(0)
        _ooxml_check(handle, extension)
        return
    if extension in {"txt", "csv", "md", "json"}:
        _check_text(handle, info.st_size)
        return
    if extension == "rtf":
        _check_rtf(handle, info.st_size)
        return
    if extension == "pdf":
        head = _read_at(handle, 0, 64)
        tail = _read_at(handle, max(0, info.st_size - 128), min(128, info.st_size))
        if not (head.startswith(b"%PDF-") and b"%%EOF" in tail):
            trace("validate", "rejected", reason="bad_signature", ext="pdf", size=info.st_size)
            raise ValueError("File content does not match its filename.")
        _check_pdf(handle)
        return
    head = _read_at(handle, 0, 64)
    tail = _read_at(handle, max(0, info.st_size - 128), min(128, info.st_size))
    valid = False
    if extension in {"jpg", "jpeg"}:
        valid = head.startswith(b"\xff\xd8\xff") and tail.endswith(b"\xff\xd9")
    elif extension == "png":
        valid = head.startswith(b"\x89PNG\r\n\x1a\n") and tail.endswith(b"IEND\xaeB`\x82")
    elif extension == "gif":
        valid = head.startswith((b"GIF87a", b"GIF89a"))
    elif extension == "avif":
        valid = len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in {
            b"avif", b"avis", b"mif1", b"msf1",
        }
    elif extension == "bmp":
        valid = head.startswith(b"BM")
    elif extension in {"tif", "tiff"}:
        valid = head.startswith((b"II*\x00", b"MM\x00*"))
    elif extension in {"heic", "heif"}:
        valid = len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in {
            b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1",
        }
    elif extension == "webp":
        valid = len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    elif extension in {"mp4", "mov", "m4a", "m4v"}:
        valid = len(head) >= 12 and head[4:8] == b"ftyp" and (
            extension != "mov" or head[8:12] in {b"qt  ", b"qt\x00\x00"}
        )
    elif extension == "3gp":
        valid = len(head) >= 12 and head[4:8] == b"ftyp" and head[8:10] == b"3g"
    elif extension in {"webm", "mkv"}:
        valid = head.startswith(b"\x1aE\xdf\xa3")
    elif extension == "mp3":
        valid = head.startswith(b"ID3") or (
            len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
        )
    elif extension == "aac":
        valid = (
            len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0
        ) or (len(head) >= 8 and head[4:8] == b"ftyp")
    elif extension in {"ogg", "opus"}:
        valid = head.startswith(b"OggS")
    elif extension == "wav":
        valid = len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    elif extension == "flac":
        valid = head.startswith(b"fLaC")
    elif extension == "pdf":
        valid = head.startswith(b"%PDF-") and b"%%EOF" in tail
    if not valid:
        trace(
            "validate",
            "rejected",
            reason="signature_mismatch",
            ext=extension,
            size=info.st_size,
            head_hex=head[:16].hex(),
            tail_hex=tail[-16:].hex(),
        )
        raise ValueError("File content does not match its filename.")

