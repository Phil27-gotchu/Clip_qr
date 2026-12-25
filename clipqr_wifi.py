"""Read active Wi-Fi details without accessing stored credentials."""
from __future__ import annotations
import ctypes
import shutil
import subprocess
import sys
from ctypes import wintypes


MACOS_WIFI_JXA = r"""
function run() {
  ObjC.import("CoreWLAN");
  var client = $.CWWiFiClient.sharedWiFiClient;
  if (!client) throw new Error("no wifi client");
  var iface = client.interface;
  if (!iface) throw new Error("no wifi interface");
  var ssid = iface.ssid;
  if (!ssid) throw new Error("not connected");
  return String(ssid) + "\t" + String(iface.security);
}
"""

# CWSecurity values from Apple's CoreWLAN headers. Enterprise modes stay manual.
_MACOS_SECURITY = {
    0: "nopass",
    1: "WEP",
    2: "WPA",
    3: "WPA",
    4: "WPA",
    5: "WPA",
    11: "WPA",
    13: "WPA",
    14: "nopass",
}
_MACOS_ENTERPRISE = {6, 7, 8, 9, 10, 12}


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


def _macos_run(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout or ""


def _macos_wifi_device(hardware_text: str | None = None) -> str:
    text = hardware_text
    if text is None:
        text = _macos_run(["networksetup", "-listallhardwareports"])
    port = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.lower().startswith("hardware port:"):
            port = line.split(":", 1)[1].strip().lower()
        elif line.lower().startswith("device:") and ("wi-fi" in port or "airport" in port):
            return line.split(":", 1)[1].strip()
    return "en0"


def _macos_networksetup_ssid(device: str) -> str:
    out = _macos_run(["networksetup", "-getairportnetwork", device]).strip()
    if not out:
        raise ValueError("Could not access Wi-Fi information; enter network details manually.")
    lowered = out.lower()
    if "not associated" in lowered or "not a wi-fi" in lowered or "error" in lowered:
        raise ValueError("This device is not connected to Wi-Fi.")
    marker = "Current Wi-Fi Network:"
    if marker.lower() in lowered:
        ssid = out.split(":", 1)[1].strip()
        if ssid:
            return ssid
    raise ValueError("This device is not connected to Wi-Fi.")


def _macos_security_name(value: object) -> str:
    try:
        code = int(str(value).strip())
    except (TypeError, ValueError):
        text = str(value or "").strip().lower()
        if not text or text in ("none", "open", "owe"):
            return "nopass"
        if "enterprise" in text or "802.1x" in text or "eap" in text:
            raise ValueError("Enterprise Wi-Fi needs manual network details.")
        if "wep" in text:
            return "WEP"
        if "wpa" in text or "psk" in text or "sae" in text:
            return "WPA"
        raise ValueError("Unsupported Wi-Fi security; enter network details manually.")
    if code in _MACOS_ENTERPRISE:
        raise ValueError("Enterprise Wi-Fi needs manual network details.")
    mapped = _MACOS_SECURITY.get(code)
    if mapped:
        return mapped
    raise ValueError("Unsupported Wi-Fi security; enter network details manually.")


def _macos_connection(
    corewlan_output: str | None = None,
    hardware_text: str | None = None,
    airport_text: str | None = None,
) -> tuple[str, str]:
    """Return (SSID, security) without reading Keychain secrets."""
    if sys.platform != "darwin" and corewlan_output is None and airport_text is None:
        raise ValueError("Current Wi-Fi detection is only available on Windows and macOS.")
    output = corewlan_output
    if output is None and shutil.which("osascript"):
        try:
            proc = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", MACOS_WIFI_JXA],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=8,
                text=True,
            )
            if proc.returncode == 0:
                output = (proc.stdout or "").strip()
        except (OSError, subprocess.TimeoutExpired):
            output = None
    if output:
        ssid, _, security = output.partition("\t")
        ssid = ssid.strip()
        if ssid:
            return ssid, _macos_security_name(security)
    device = _macos_wifi_device(hardware_text)
    if airport_text is None:
        ssid = _macos_networksetup_ssid(device)
    else:
        text = airport_text.strip()
        if "not associated" in text.lower() or not text:
            raise ValueError("This device is not connected to Wi-Fi.")
        ssid = text.split(":", 1)[-1].strip() if ":" in text else text
        if not ssid:
            raise ValueError("This device is not connected to Wi-Fi.")
    # Security is unknown without CoreWLAN; ask the user instead of reading Keychain.
    return ssid, "WPA"


def current_network() -> tuple[str, str, str | None]:
    """Return active SSID, security and None (saved passwords are never read)."""
    if sys.platform == "darwin":
        ssid, security = _macos_connection()
        return ssid, security, None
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
