"""Fail-closed Windows receive storage with private staging and atomic publish."""

from __future__ import annotations

import ctypes
import datetime as _datetime
import logging
import os
import re
import secrets
import shutil
import sys
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from .validation import validate_content, validate_name

_GIB = 1024**3
_MAX_FILE = 2 * _GIB
_MAX_BATCH = 5 * _GIB
_STAGE_PREFIX = "clipqr-"
_STAGE_NAME_RE = re.compile(r"clipqr-[0-9a-f]{32}\.part\Z")
_MOTW = b"[ZoneTransfer]\r\nZoneId=3\r\n"
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_FILE_SHARE_ALL = 0x7
_FILE_SHARE_READ = 0x1
_OPEN_EXISTING = 3
_CREATE_NEW = 1
_FILE_ATTRIBUTE_NORMAL = 0x80
_FILE_RENAME_INFO_EX = 3
_FILE_RENAME_FLAG_POSIX_SEMANTICS = 0x2
_LOG = logging.getLogger(__name__)


def _windows() -> None:
    if sys.platform != "win32":
        raise OSError("Secure receive storage is available only on Windows.")


def _kernel():
    _windows()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _raise_last_error(message: str) -> None:
    code = ctypes.get_last_error()
    raise OSError(code, message)


def _known_downloads() -> Path:
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.WinDLL("ole32", use_last_error=True)
    guid = ctypes.c_byte * 16
    folder_id = guid(
        0x90, 0xE2, 0x4D, 0x37, 0x3F, 0x12, 0x65, 0x45,
        0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B,
    )
    result = ctypes.c_wchar_p()
    shell.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(guid), wintypes.DWORD, wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    status = shell.SHGetKnownFolderPath(
        ctypes.cast(ctypes.byref(folder_id), ctypes.POINTER(guid)),
        0, None, ctypes.byref(result)
    )
    if status < 0 or not result.value:
        raise OSError("Could not locate the local Known Downloads folder.")
    try:
        return Path(result.value)
    finally:
        ole.CoTaskMemFree(ctypes.cast(result, ctypes.c_void_p))


def _directory_handle(path: Path) -> int:
    kernel = _kernel()
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    handle = kernel.CreateFileW(
        # Deliberately omit FILE_SHARE_DELETE: while retained, this handle
        # prevents the checked directory (or an ancestor) being renamed away.
        str(path), 0x00020083, _FILE_SHARE_READ | 0x2, None, _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    value = ctypes.cast(handle, ctypes.c_void_p).value
    if value == _INVALID_HANDLE or not value:
        _raise_last_error("Could not pin receive directory.")
    class Info(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]
    info = Info()
    if not kernel.GetFileInformationByHandleEx(
        handle, 9, ctypes.byref(info), ctypes.sizeof(info)
    ):
        kernel.CloseHandle(handle)
        _raise_last_error("Could not inspect receive directory.")
    if not (info.attributes & 0x10) or info.attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        kernel.CloseHandle(handle)
        raise OSError("Receive directory is not a plain directory.")
    return value


def _private_directory(path: Path) -> None:
    """Create a directory with a protected DACL granting access only to this user."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = _kernel()
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi.SetKernelObjectSecurity.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID
    ]
    advapi.SetKernelObjectSecurity.restype = wintypes.BOOL
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, wintypes.LPVOID]
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        _raise_last_error("Could not identify current user for staging ACL.")
    try:
        needed = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not needed.value or needed.value > 65536:
            raise OSError("Could not read current user identity.")
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buffer, needed, ctypes.byref(needed)):
            _raise_last_error("Could not read current user identity.")
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        string_sid = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(string_sid)):
            _raise_last_error("Could not create staging ACL.")
        try:
            descriptor = wintypes.LPVOID()
            sddl = f"D:P(A;OICI;FA;;;{string_sid.value})"
            if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(descriptor), None
            ):
                _raise_last_error("Could not create staging ACL.")
            try:
                class SecurityAttributes(ctypes.Structure):
                    _fields_ = [
                        ("length", wintypes.DWORD),
                        ("descriptor", wintypes.LPVOID),
                        ("inherit", wintypes.BOOL),
                    ]
                attributes = SecurityAttributes(
                    ctypes.sizeof(SecurityAttributes), descriptor, False
                )
                if (
                    not kernel.CreateDirectoryW(str(path), ctypes.byref(attributes))
                    and ctypes.get_last_error() != 183
                ):
                    _raise_last_error("Could not create private staging directory.")
                # Existing staging folders must also carry this exact protected ACL.
                handle = kernel.CreateFileW(
                    str(path), 0x00040000, _FILE_SHARE_ALL, None, _OPEN_EXISTING,
                    _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None,
                )
                value = ctypes.cast(handle, ctypes.c_void_p).value
                if value == _INVALID_HANDLE or not value:
                    _raise_last_error("Could not inspect staging ACL.")
                try:
                    if not advapi.SetKernelObjectSecurity(handle, 0x4, descriptor):
                        _raise_last_error("Could not secure staging directory.")
                finally:
                    kernel.CloseHandle(handle)
            finally:
                kernel.LocalFree(descriptor)
        finally:
            kernel.LocalFree(string_sid)
    finally:
        kernel.CloseHandle(token)


def _current_user_sid() -> str:
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = _kernel()
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)
    ]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        _raise_last_error("Could not identify current user for cleanup.")
    try:
        needed = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not needed.value or needed.value > 65536:
            raise OSError("Could not read current user identity.")
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buffer, needed, ctypes.byref(needed)):
            _raise_last_error("Could not read current user identity.")
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        string_sid = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(string_sid)):
            _raise_last_error("Could not create cleanup ACL identity.")
        try:
            return string_sid.value
        finally:
            kernel.LocalFree(string_sid)
    finally:
        kernel.CloseHandle(token)


def _has_private_user_acl(directory_handle: int) -> bool:
    """Require the exact protected user-only ACL installed on private staging."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = _kernel()
    pointer = ctypes.c_void_p
    advapi.GetSecurityInfo.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(pointer), ctypes.POINTER(pointer), ctypes.POINTER(pointer),
        ctypes.POINTER(pointer), ctypes.POINTER(pointer),
    ]
    advapi.GetSecurityInfo.restype = wintypes.DWORD
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        pointer, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    acl = pointer()
    descriptor = pointer()
    status = advapi.GetSecurityInfo(
        directory_handle, 1, 0x4, None, None, ctypes.byref(acl), None,
        ctypes.byref(descriptor),
    )
    if status != 0:
        raise OSError(status, "Could not inspect private staging ACL.")
    try:
        sddl = wintypes.LPWSTR()
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, 0x4, ctypes.byref(sddl), None
        ):
            _raise_last_error("Could not inspect private staging ACL.")
        try:
            expected = f"D:P(A;OICI;FA;;;{_current_user_sid()})"
            return sddl.value.casefold() == expected.casefold()
        finally:
            kernel.LocalFree(sddl)
    finally:
        kernel.LocalFree(descriptor)


def _delete_stale_partial(path: Path, cutoff: float) -> bool:
    """Delete one old regular partial only while holding an exclusive no-follow handle."""
    kernel = _kernel()
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(
        str(path), _DELETE | 0x80, 0, None, _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    value = ctypes.cast(handle, ctypes.c_void_p).value
    if value == _INVALID_HANDLE or not value:
        return False  # Active/open file or a path that changed during enumeration.
    try:
        class BasicInfo(ctypes.Structure):
            _fields_ = [
                ("creation", ctypes.c_longlong),
                ("last_access", ctypes.c_longlong),
                ("last_write", ctypes.c_longlong),
                ("change", ctypes.c_longlong),
                ("attributes", wintypes.DWORD),
            ]

        info = BasicInfo()
        if not kernel.GetFileInformationByHandleEx(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info)
        ):
            return False
        cutoff_filetime = int((cutoff + 11_644_473_600) * 10_000_000)
        if (
            info.attributes & (0x10 | _FILE_ATTRIBUTE_REPARSE_POINT)
            or info.last_write >= cutoff_filetime
        ):
            return False
        class Disposition(ctypes.Structure):
            _fields_ = [("delete_file", ctypes.c_ubyte)]

        disposition = Disposition(1)
        if not kernel.SetFileInformationByHandle(
            handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)
        ):
            raise OSError(ctypes.get_last_error(), "Could not remove stale partial.")
        return True
    finally:
        kernel.CloseHandle(handle)


def _rename_by_handle(handle, target_name: str, parent_handle: int, target: Path) -> Path:
    kernel = _kernel()
    kernel.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    class RenameInfo(ctypes.Structure):
        _fields_ = [
            ("flags", wintypes.DWORD),
            ("root", wintypes.HANDLE),
            ("length", wintypes.DWORD),
            ("name", wintypes.WCHAR * 1),
        ]
    encoded = str(target).encode("utf-16-le")
    # Include the structure's trailing alignment padding as required by the
    # Win32 variable-length information buffer contract.
    size = ctypes.sizeof(RenameInfo) + len(encoded)
    memory = ctypes.create_string_buffer(size)
    info = ctypes.cast(memory, ctypes.POINTER(RenameInfo)).contents
    info.flags = 0  # No replace: existing destination is an error.
    # Win32 rejects RootDirectory-relative FILE_RENAME_INFO through this API
    # on supported Windows builds. The destination chain remains pinned by
    # open directory handles that deny FILE_SHARE_DELETE.
    info.root = None
    info.length = len(encoded)
    ctypes.memmove(ctypes.addressof(info) + RenameInfo.name.offset, encoded, len(encoded))
    if not kernel.SetFileInformationByHandle(handle, _FILE_RENAME_INFO_EX, memory, size):
        _raise_last_error("Atomic no-overwrite publication failed.")
    return target


class Store:
    """Windows Known Downloads destination and bounded transfer reservation."""

    def __init__(self) -> None:
        _windows()
        downloads = _known_downloads()
        self._downloads = downloads
        self._base = downloads / "ClipQR"
        self._folder = self._base / _datetime.date.today().isoformat()
        self._closed = False
        self._stages: set[Staged] = set()
        get_drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        get_drive_type.argtypes = [wintypes.LPCWSTR]
        get_drive_type.restype = wintypes.UINT
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        get_volume_path = kernel.GetVolumePathNameW
        get_volume_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_volume_path.restype = wintypes.BOOL
        volume_root = ctypes.create_unicode_buffer(32768)
        if not get_volume_path(str(downloads), volume_root, len(volume_root)):
            _raise_last_error("Could not resolve the Known Downloads volume.")
        if get_drive_type(volume_root.value) != 3:
            raise OSError("Receive destination must be on a local fixed disk.")
        folded = str(downloads).casefold()
        sync_roots = (
            os.environ.get("OneDrive", ""),
            os.environ.get("OneDriveConsumer", ""),
            os.environ.get("OneDriveCommercial", ""),
            os.environ.get("Dropbox", ""),
        )
        sync_markers = (
            "\\onedrive", "\\dropbox", "\\google drive", "\\icloud drive", "\\box"
        )
        if any(
            root and folded.startswith(str(Path(root)).casefold())
            for root in sync_roots
        ) or any(marker in folded for marker in sync_markers):
            raise OSError("Synced receive destinations are not supported.")
        self._base.mkdir(exist_ok=True)
        self._folder.mkdir(exist_ok=True)
        self._ancestor_handles = []
        self._folder_handle = None
        self._stage_handle = None
        self._stages = set()
        self._closed = False
        try:
            self._ancestor_handles.append(_directory_handle(downloads))
            self._ancestor_handles.append(_directory_handle(self._base))
            self._folder_handle = _directory_handle(self._folder)
            self._stage_dir = self._folder / ".clipqr-staging"
            _private_directory(self._stage_dir)
            self._stage_handle = _directory_handle(self._stage_dir)
        except BaseException:
            self.close()
            raise
        self._cleanup_stale()

    @property
    def folder(self) -> Path:
        return self._folder

    def _ensure_open(self) -> None:
        if self._closed:
            raise OSError("Receive store is closed.")

    def _cleanup_stale(self) -> None:
        cutoff = _datetime.datetime.now().timestamp() - 7 * 86400
        deleted = 0
        try:
            date_entries = os.scandir(self._base)
        except OSError:
            _LOG.warning("Could not scan receive date folders for stale partials.")
            return
        with date_entries:
            for date_entry in date_entries:
                if deleted >= 8:
                    return
                try:
                    date_value = _datetime.date.fromisoformat(date_entry.name)
                    if date_value.isoformat() != date_entry.name:
                        continue
                    if date_entry.stat(follow_symlinks=False).st_file_attributes & (
                        _FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        continue
                    if not date_entry.is_dir(follow_symlinks=False):
                        continue
                    date_dir = self._base / date_entry.name
                    date_handle = _directory_handle(date_dir)
                except ValueError:
                    continue
                except OSError:
                    _LOG.warning("Skipped receive date folder during cleanup.")
                    continue
                try:
                    stage_dir = date_dir / ".clipqr-staging"
                    try:
                        stage_handle = _directory_handle(stage_dir)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        _LOG.warning("Skipped staging directory during cleanup.")
                        continue
                    try:
                        if not _has_private_user_acl(stage_handle):
                            _LOG.warning("Skipped stale cleanup for non-private staging.")
                            continue
                        with os.scandir(stage_dir) as partials:
                            for partial in partials:
                                if deleted >= 8:
                                    return
                                if not _STAGE_NAME_RE.fullmatch(partial.name):
                                    continue
                                try:
                                    if _delete_stale_partial(
                                        stage_dir / partial.name, cutoff
                                    ):
                                        deleted += 1
                                except OSError:
                                    _LOG.warning("Skipped stale partial during cleanup.")
                    except OSError:
                        _LOG.warning("Skipped staging directory during cleanup.")
                    finally:
                        _kernel().CloseHandle(stage_handle)
                finally:
                    _kernel().CloseHandle(date_handle)

    def check(self, total_bytes: int) -> None:
        self._ensure_open()
        if type(total_bytes) is not int or not 0 <= total_bytes <= _MAX_BATCH:
            raise ValueError("Transfer size is outside the allowed range.")
        if shutil.disk_usage(self._folder).free - total_bytes < _GIB:
            raise OSError("Not enough free space for this transfer.")

    def begin(self, name: str, size: int) -> Staged:
        self._ensure_open()
        safe_name = validate_name(name)
        if type(size) is not int or not 0 < size <= _MAX_FILE:
            raise ValueError("Transfer size is outside the allowed range.")
        self.check(size)
        stage = Staged(self, safe_name, size)
        self._stages.add(stage)
        return stage

    def close(self) -> None:
        if self._closed:
            return
        for stage in tuple(self._stages):
            stage.abort()
        kernel = _kernel()
        seen: set[int] = set()
        for handle in (self._stage_handle, self._folder_handle, *self._ancestor_handles):
            if handle is not None and id(handle) not in seen:
                seen.add(id(handle))
                kernel.CloseHandle(handle)
        self._stage_handle = None
        self._folder_handle = None
        self._ancestor_handles.clear()
        self._closed = True


class Staged:
    def __init__(self, store: Store, name: str, size: int) -> None:
        self._store = store
        self.name = name
        self.size = size
        self.path = store._stage_dir / f"{_STAGE_PREFIX}{secrets.token_hex(16)}.part"
        self._written = 0
        self._done = False
        kernel = _kernel()
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        create_handle = kernel.CreateFileW(
            str(self.path), _GENERIC_WRITE | _DELETE, 0, None, _CREATE_NEW,
            _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        value = ctypes.cast(create_handle, ctypes.c_void_p).value
        if value == _INVALID_HANDLE or not value:
            _raise_last_error("Could not create private staging file.")
        kernel.CloseHandle(create_handle)
        try:
            # The ADS is created before the data stream is opened with share-read
            # only, so the restrictive handle never blocks its own MOTW write.
            self._mark_attachment()
            handle = kernel.CreateFileW(
                str(self.path), _GENERIC_READ | _GENERIC_WRITE | _DELETE,
                _FILE_SHARE_READ, None, _OPEN_EXISTING,
                _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT, None,
            )
            value = ctypes.cast(handle, ctypes.c_void_p).value
            if value == _INVALID_HANDLE or not value:
                _raise_last_error("Could not open protected staging file.")
            self._handle = handle
            fd = msvcrt_open_osfhandle(
                ctypes.cast(handle, ctypes.c_void_p).value,
                os.O_RDWR | os.O_BINARY,
            )
            try:
                self._file = os.fdopen(fd, "r+b", buffering=256 * 1024)
            except BaseException:
                os.close(fd)
                self._handle = None
                raise
        except BaseException:
            if getattr(self, "_handle", None) is not None and getattr(self, "_file", None) is None:
                try:
                    kernel.CloseHandle(self._handle)
                except OSError:
                    pass
                self._handle = None
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def write(self, data: bytes) -> None:
        self._store._ensure_open()
        if self._done or self._file.closed:
            raise OSError("Staging file is no longer writable.")
        if not isinstance(data, bytes) or not data:
            raise ValueError("Staging writes must be non-empty bytes.")
        if self._written + len(data) > self.size:
            raise ValueError("Transfer exceeds its declared length.")
        self._file.write(data)
        self._written += len(data)

    def _mark_attachment(self) -> None:
        stream = str(self.path) + ":Zone.Identifier"
        try:
            with open(stream, "xb") as attachment:
                attachment.write(_MOTW)
                attachment.flush()
                os.fsync(attachment.fileno())
        except OSError as error:
            raise OSError("Could not apply Windows attachment protection.") from error
        with open(stream, "rb") as check:
            if check.read(256) != _MOTW:
                raise OSError("Windows attachment protection could not be verified.")

    def commit(self, publish: Callable[[Callable[[], Path]], Path]) -> Path:
        self._store._ensure_open()
        if self._done:
            raise OSError("Staging file is no longer available.")
        if not callable(publish):
            raise TypeError("publish must be callable.")
        if self._written != self.size:
            raise ValueError("Transfer length does not match its declaration.")
        result: Path | None = None
        try:
            self._file.flush()
            os.fsync(self._file.fileno())
            validate_content(self.path, self.name, self._file)
            final_name = f"{self.path.stem[7:]}-{self.name}"
            final_path = self._store._folder / final_name
            invoked = False

            def rename() -> Path:
                nonlocal invoked, result
                if invoked:
                    raise PermissionError("Publication callback may be used only once.")
                invoked = True
                result = _rename_by_handle(
                    self._handle, final_name, self._store._folder_handle, final_path
                )
                self._file.close()
                return result

            published = publish(rename)
            if not invoked or result is None or Path(published) != result:
                raise PermissionError("Publication callback did not complete atomically.")
            self._done = True
            self._store._stages.discard(self)
            return result
        except BaseException:
            if result is None:
                self.abort()
            raise

    def abort(self) -> None:
        if self._done:
            return
        self._done = True
        self._store._stages.discard(self)
        try:
            if not self._file.closed:
                self._file.close()
        except OSError:
            pass
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def msvcrt_open_osfhandle(handle, flags: int) -> int:
    import msvcrt

    return msvcrt.open_osfhandle(handle, flags)
