"""Offline tests for Windows Wi-Fi QR helpers; no WLAN APIs are called."""

import importlib.machinery
import importlib.util
import ctypes
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("clipqr_wifi", str(ROOT / "clipqr_wifi.py"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
wifi = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(wifi)

CLIPQR_LOADER = importlib.machinery.SourceFileLoader("clipqr_wifi_backend", str(ROOT / "clipqr"))
CLIPQR_SPEC = importlib.util.spec_from_loader(CLIPQR_LOADER.name, CLIPQR_LOADER)
clipqr = importlib.util.module_from_spec(CLIPQR_SPEC)
CLIPQR_LOADER.exec_module(clipqr)


class CurrentNetworkTests(unittest.TestCase):
    def test_supported_personal_and_open_security(self):
        for auth, expected in ((1, "nopass"), (2, "WEP"), (4, "WPA"), (7, "WPA"), (9, "WPA"), (10, "nopass")):
            with self.subTest(auth=auth), \
                 patch.object(wifi.sys, "platform", "win32"), \
                 patch.object(wifi, "_windows_connection", return_value=("Test", auth << 16)):
                self.assertEqual(wifi.current_network(), ("Test", expected, None))

    def test_wep_cipher_with_open_auth(self):
        with patch.object(wifi.sys, "platform", "win32"), \
             patch.object(wifi, "_windows_connection", return_value=("Legacy", (1 << 16) | 1)):
            self.assertEqual(wifi.current_network(), ("Legacy", "WEP", None))

    def test_enterprise_and_unsupported_networks_require_manual_details(self):
        for auth in (3, 6, 8, 11, 42):
            with self.subTest(auth=auth), \
                 patch.object(wifi.sys, "platform", "win32"), \
                 patch.object(wifi, "_windows_connection", return_value=("Corp", auth << 16)):
                with self.assertRaisesRegex(ValueError, "manual|Unsupported"):
                    wifi.current_network()

    def test_no_connection_error_passes_through(self):
        with patch.object(wifi.sys, "platform", "win32"), \
             patch.object(wifi, "_windows_connection", side_effect=ValueError("not connected")):
            with self.assertRaisesRegex(ValueError, "not connected"):
                wifi.current_network()

    def test_native_buffer_offsets_multiple_adapters_and_cleanup(self):
        # Build buffers using the Windows SDK's documented offsets, not the
        # implementation's private ctypes declarations.
        interface_size = 16 + 512 + 4
        listing = ctypes.create_string_buffer(8 + 2 * interface_size)
        ctypes.c_uint32.from_buffer(listing, 0).value = 2
        ctypes.c_uint32.from_buffer(listing, 8).value = 101
        ctypes.c_uint32.from_buffer(listing, 8 + interface_size).value = 202
        connected = ctypes.create_string_buffer(604)
        ctypes.c_uint32.from_buffer(connected, 0).value = 1
        ctypes.c_uint32.from_buffer(connected, 520).value = 3
        ctypes.memmove(ctypes.addressof(connected) + 524, b"Lab", 3)
        ctypes.c_uint32.from_buffer(connected, 596).value = 9  # WPA3-SAE
        ctypes.c_uint32.from_buffer(connected, 600).value = 4
        disconnected = ctypes.create_string_buffer(604)

        class FakeApi:
            def __init__(self):
                self.freed = []
                self.queries = []

            @staticmethod
            def _set_pointer(out_arg, address):
                ctypes.cast(out_arg, ctypes.POINTER(ctypes.c_void_p))[0] = address

            def WlanOpenHandle(self, _version, _reserved, negotiated, handle):
                ctypes.cast(negotiated, ctypes.POINTER(ctypes.c_uint32))[0] = 2
                ctypes.cast(handle, ctypes.POINTER(ctypes.c_void_p))[0] = 123
                return 0

            def WlanEnumInterfaces(self, _handle, _reserved, out):
                self._set_pointer(out, ctypes.addressof(listing))
                return 0

            def WlanQueryInterface(self, _handle, guid_ptr, _opcode, _reserved, size, out, _value):
                guid = ctypes.cast(guid_ptr, ctypes.POINTER(ctypes.c_uint32))[0]
                self.queries.append(guid)
                buffer = disconnected if guid == 101 else connected
                ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32))[0] = ctypes.sizeof(buffer)
                self._set_pointer(out, ctypes.addressof(buffer))
                return 0

            def WlanFreeMemory(self, pointer):
                self.freed.append(pointer.value)

            def WlanCloseHandle(self, *_args):
                return 0

        api = FakeApi()
        with patch.object(wifi.sys, "platform", "win32"), patch.object(
            ctypes, "WinDLL", return_value=api, create=True
        ):
            self.assertEqual(wifi.current_network(), ("Lab", "WPA", None))
        self.assertEqual(api.queries, [101, 202])
        self.assertEqual(len(api.freed), 3)

    def test_authentication_algorithm_mapping(self):
        for auth, expected in ((8, "enterprise"), (9, "WPA"), (10, "nopass"), (11, "enterprise")):
            with self.subTest(auth=auth), \
                 patch.object(wifi.sys, "platform", "win32"), \
                 patch.object(wifi, "_windows_connection", return_value=("Test", auth << 16)):
                if expected == "enterprise":
                    with self.assertRaisesRegex(ValueError, "Enterprise"):
                        wifi.current_network()
                else:
                    self.assertEqual(wifi.current_network(), ("Test", expected, None))


class PayloadTests(unittest.TestCase):
    def test_password_and_ssid_use_backend_escaping(self):
        self.assertEqual(
            wifi.wifi_payload(clipqr, 'Lab; "5G"', "WPA", r"p;a:ss\\word"),
            'WIFI:T:WPA;S:Lab\\; \\"5G\\";P:p\\;a\\:ss\\\\\\\\word;;',
        )

    def test_open_payload_and_security_validation(self):
        self.assertEqual(wifi.wifi_payload(clipqr, "Guest", "nopass", None), "WIFI:T:nopass;S:Guest;;")
        for args in (("x", "WPA", None), ("", "nopass", None), ("x", "enterprise", "pw")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                wifi.wifi_payload(clipqr, *args)


if __name__ == "__main__":
    unittest.main()
