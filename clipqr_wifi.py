"""Read active Windows Wi-Fi details without accessing stored credentials."""
from __future__ import annotations
import ctypes
import sys
from ctypes import wintypes


def _windows_connection() -> tuple[str, int]:
    """Return (SSID, encoded auth/cipher) from the native WLAN API."""
    if sys.platform != "win32":
        raise ValueError("Current Wi-Fi detection is only available on Windows.")

    DWORD = ctypes.c_uint32
    WORD = ctypes.c_uint16
    ULONG = ctypes.c_uint32
    BOOL = ctypes.c_int32
    WCHAR = ctypes.c_uint16

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", DWORD), ("Data2", WORD),
                    ("Data3", WORD), ("Data4", ctypes.c_ubyte * 8)]
    class InterfaceInfo(ctypes.Structure):
        _fields_ = [("guid", GUID), ("description", WCHAR * 256), ("state", DWORD)]
    class InterfaceList(ctypes.Structure):
        _fields_ = [("count", DWORD), ("index", DWORD), ("items", InterfaceInfo * 1)]
    class Dot11Ssid(ctypes.Structure):
        _fields_ = [("length", ULONG), ("bytes", ctypes.c_ubyte * 32)]
    class Association(ctypes.Structure):
        _fields_ = [("ssid", Dot11Ssid), ("type", DWORD), ("bssid", ctypes.c_ubyte * 6),
                    ("physical", DWORD), ("phyIndex", DWORD), ("quality", DWORD),
                    ("rx", ULONG), ("tx", ULONG)]
    class Security(ctypes.Structure):
        _fields_ = [("enabled", BOOL), ("oneXEnabled", BOOL), ("auth", DWORD), ("cipher", DWORD)]
    class Connection(ctypes.Structure):
        _fields_ = [("state", DWORD), ("mode", DWORD),
                    ("profile", WCHAR * 256), ("association", Association), ("security", Security)]

    api = ctypes.WinDLL("wlanapi.dll")
    handle, version = wintypes.HANDLE(), DWORD()
    if api.WlanOpenHandle(2, None, ctypes.byref(version), ctypes.byref(handle)):
        raise ValueError("Could not access Wi-Fi information; enter network details manually.")
    try:
        listing = ctypes.c_void_p()
        if api.WlanEnumInterfaces(handle, None, ctypes.byref(listing)) or not listing:
            raise ValueError("No Wi-Fi interface is available.")
        try:
            items = ctypes.cast(listing, ctypes.POINTER(InterfaceList)).contents
            count = items.count
            base = ctypes.addressof(items) + InterfaceList.items.offset
            for i in range(count):
                info = ctypes.cast(base + i * ctypes.sizeof(InterfaceInfo),
                                   ctypes.POINTER(InterfaceInfo)).contents
                size, opcode, data = DWORD(), DWORD(), ctypes.c_void_p()
                # wlan_intf_opcode_current_connection = 7
                if api.WlanQueryInterface(handle, ctypes.byref(info.guid), 7, None,
                                          ctypes.byref(size), ctypes.byref(data), ctypes.byref(opcode)):
                    continue
                try:
                    if not data or size.value < ctypes.sizeof(Connection):
                        continue
                    connection = ctypes.cast(data, ctypes.POINTER(Connection)).contents
                    if connection.state != 1:
                        continue
                    value = connection.association.ssid
                    ssid = bytes(value.bytes[:value.length]).decode("utf-8", "replace")
                    if ssid:
                        return ssid, (connection.security.auth << 16) | connection.security.cipher
                finally:
                    api.WlanFreeMemory(data)
        finally:
            api.WlanFreeMemory(listing)
    finally:
        api.WlanCloseHandle(handle, None)
    raise ValueError("This device is not connected to Wi-Fi.")


def current_network() -> tuple[str, str, str | None]:
    """Return active SSID, security and None (saved passwords are never read)."""
    ssid, encoded = _windows_connection()
    auth, cipher = encoded >> 16, encoded & 0xffff
    if auth == 1:
        return ssid, "WEP" if cipher in (1, 5, 0x101) else "nopass", None
    if auth == 2:
        return ssid, "WEP", None
    if auth in (3, 6, 8, 11):
        raise ValueError("Enterprise Wi-Fi needs manual network details.")
    if auth in (4, 7, 9):
        return ssid, "WPA", None
    if auth == 10:
        return ssid, "nopass", None
    raise ValueError("Unsupported Wi-Fi security; enter network details manually.")


def wifi_payload(clipqr, ssid: str, security: str, password: str | None) -> str:
    """Build a Wi-Fi QR payload using ClipQR's canonical value escaping."""
    if security not in ("WPA", "WEP", "nopass"):
        raise ValueError("Security must be WPA, WEP, or nopass.")
    if not ssid:
        raise ValueError("SSID cannot be empty.")
    if security == "nopass":
        if password:
            raise ValueError("An open network must not have a password.")
        return f"WIFI:T:nopass;S:{clipqr.format_wifi_qr_value(ssid)};;"
    if not password:
        raise ValueError("Enter the Wi-Fi password manually.")
    return f"WIFI:T:{security};S:{clipqr.format_wifi_qr_value(ssid)};P:{clipqr.format_wifi_qr_value(password)};;"
