"""Tests for privacy-preserving Receive diagnostics logging."""
from __future__ import annotations

import json
import math
import os
import stat
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from clipqr_receive.diaglog import Diagnostics


def _lines(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)

    def test_default_path_uses_localappdata_and_private_parent(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp)}):
            diagnostics = Diagnostics()
        expected = self.tmp / "ClipQR" / "receive.log"
        self.assertEqual(diagnostics.path, expected)
        self.assertTrue(diagnostics.record("started", **{"from": "idle", "to": "pairing"}))
        self.assertTrue(expected.is_file())
        self.assertTrue(expected.parent.is_dir())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(expected.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(expected.stat().st_mode), 0o600)

    def test_default_path_never_falls_back_to_cwd(self):
        home = self.tmp / "home"
        home.mkdir()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LOCALAPPDATA", None)
            with patch.object(Path, "home", return_value=home):
                diagnostics = Diagnostics()
        expected = home / "AppData" / "Local" / "ClipQR" / "receive.log"
        self.assertEqual(diagnostics.path, expected)
        self.assertTrue(diagnostics.path.is_absolute())
        with (
            patch.dict(os.environ, {"LOCALAPPDATA": "relative-directory"}),
            patch.object(Path, "home", return_value=home),
        ):
            relative = Diagnostics()
        self.assertEqual(relative.path, expected)
        self.assertNotEqual(relative.path, Path("relative-directory") / "ClipQR" / "receive.log")

    def test_record_emits_utc_json_line_with_safe_fields(self):
        path = self.tmp / "ClipQR" / "receive.log"
        diagnostics = Diagnostics(path)
        self.assertTrue(
            diagnostics.record(
                "state_changed",
                **{"from": "pairing", "to": "approved"},
                reason="user_approved",
                code=7,
                ok=True,
                count=3,
                bytes=4096,
                duration_ms=12.5,
                type="host",
                ipv4="192.168.1.42",
                kind="wifi",
            )
        )
        raw = path.read_text(encoding="utf-8")
        self.assertEqual(raw.count("\n"), 1)
        entry = json.loads(raw)
        self.assertEqual(entry["event"], "state_changed")
        self.assertRegex(
            entry["timestamp"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"
        )
        parsed = datetime.fromisoformat(entry["timestamp"])
        self.assertEqual(parsed.utcoffset().total_seconds(), 0)
        self.assertEqual(entry["from"], "pairing")
        self.assertEqual(entry["to"], "approved")
        self.assertEqual(entry["reason"], "user_approved")
        self.assertIs(entry["code"], 7)
        self.assertIs(entry["ok"], True)
        self.assertEqual(entry["count"], 3)
        self.assertEqual(entry["bytes"], 4096)
        self.assertEqual(entry["duration_ms"], 12.5)
        self.assertEqual(entry["type"], "host")
        self.assertEqual(entry["ipv4"], "192.168.1.0/24")
        self.assertEqual(entry["kind"], "wifi")
        self.assertNotIn("192.168.1.42", raw)

    def test_unsafe_fields_and_values_are_dropped_without_leaking(self):
        path = self.tmp / "receive.log"
        diagnostics = Diagnostics(path)
        marker = "TOPSECRET-marker"
        self.assertTrue(
            diagnostics.record(
                "transfer",
                **{
                    "from": "connected",
                    "to": "receiving",
                    "reason": "ok",
                    "code": True,
                    "count": 2,
                    "sent_bytes": 100,
                    "duration_ms": 8,
                    "type": "srflx",
                    "ipv4": "10.20.30.40",
                    "kind": "ethernet",
                    "exception": f"ValueError: {marker}",
                    "url": f"https://example.test/?token={marker}",
                    "secret": marker,
                    "content": marker,
                    "filename": f"{marker}.txt",
                    "path": f"C:\\Users\\me\\{marker}.txt",
                    "message": marker,
                    "token": marker,
                    "error": marker,
                    "nested": {"value": marker},
                    "items_list": [marker],
                },
            )
        )
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn(marker, raw)
        self.assertNotIn("example.test", raw)
        self.assertNotIn("10.20.30.40", raw)
        entry = json.loads(raw)
        self.assertEqual(
            set(entry),
            {
                "timestamp", "event", "from", "to", "reason", "code", "count",
                "sent_bytes", "duration_ms", "type", "ipv4", "kind",
            },
        )
        self.assertEqual(entry["ipv4"], "10.20.30.0/24")
        self.assertIs(entry["code"], True)

    def test_bad_values_on_allowed_fields_are_rejected(self):
        path = self.tmp / "receive.log"
        diagnostics = Diagnostics(path)
        bad_fields = {
            "from": "C:\\Users\\me\\secret.txt",
            "to": "not a state with secret",
            "reason": "secret-token-value",
            "code": "secret",
            "reason_code": 10**9,
            "count": -1,
            "bytes": "1234",
            "duration_ms": math.nan,
            "type": "secret.txt",
            "ipv4": "192.168.1.999",
            "kind": "wifi secret",
            "ok": "yes",
        }
        self.assertTrue(diagnostics.record("drop_check", **bad_fields))
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("secret", raw)
        entry = json.loads(raw)
        self.assertEqual(set(entry), {"timestamp", "event"})

        more_bad = {
            "duration_ms": math.inf,
            "elapsed_ms": -5,
            "code": 10**9,
            "count": True,
            "bytes": True,
            "ipv4": "https://192.168.1.2/",
            "type": "https://example.test/candidate",
            "kind": "C:\\secret",
            "reason": "secret.txt",
        }
        self.assertTrue(diagnostics.record("drop_check", **more_bad))
        entry = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(set(entry), {"timestamp", "event"})

        self.assertTrue(
            diagnostics.record(
                "drop_check",
                reason=42,
                reason_code=False,
                ipv4="2001:db8::1",
                kind="wifi",
                type="relay",
            )
        )
        entry = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(entry["reason"], 42)
        self.assertIs(entry["reason_code"], False)
        self.assertNotIn("ipv4", entry)
        self.assertEqual(entry["kind"], "wifi")
        self.assertEqual(entry["type"], "relay")

    def test_unsafe_events_are_not_written(self):
        path = self.tmp / "receive.log"
        diagnostics = Diagnostics(path)
        bad_events = [
            "https://example.test/?token=secret",
            "ValueError: secret token",
            "C:\\Users\\me\\secret.txt",
            "secret.txt",
            "has space",
            "UPPER_CASE",
            "",
            "x" * 49,
            "event;secret",
            123,
            None,
        ]
        for event in bad_events:
            self.assertFalse(diagnostics.record(event, count=1))
        self.assertFalse(path.exists())
        self.assertTrue(diagnostics.record("valid_event", count=1))
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("secret", raw)
        self.assertEqual(len(_lines(path)), 1)

    def test_rolling_files_are_bounded_and_ordered(self):
        path = self.tmp / "receive.log"
        diagnostics = Diagnostics(path, max_bytes=320, backups=2)
        for index in range(100):
            self.assertTrue(
                diagnostics.record(
                    "transfer", count=index, bytes=1000 + index, reason="ok"
                )
            )
        files = [
            path,
            Path(f"{path}.1"),
            Path(f"{path}.2"),
        ]
        self.assertTrue(path.exists())
        self.assertTrue(Path(f"{path}.1").exists())
        self.assertTrue(Path(f"{path}.2").exists())
        self.assertFalse(Path(f"{path}.3").exists())
        total = 0
        for item in files:
            size = item.stat().st_size
            self.assertLessEqual(size, 320)
            total += size
        self.assertLessEqual(total, 320 * 3)

        entries = diagnostics.tail(1000)
        counts = [entry["count"] for entry in entries]
        self.assertEqual(counts, sorted(counts))
        self.assertEqual(counts[-1], 99)
        self.assertNotIn(0, counts)
        self.assertLessEqual(len(entries), 9)

    def test_no_backups_keeps_single_bounded_file(self):
        path = self.tmp / "single.log"
        diagnostics = Diagnostics(path, max_bytes=240, backups=0)
        for index in range(30):
            self.assertTrue(diagnostics.record("transfer", count=index))
        self.assertFalse(Path(f"{path}.1").exists())
        self.assertLessEqual(path.stat().st_size, 240)
        entries = diagnostics.tail(50)
        self.assertTrue(entries)
        self.assertEqual(entries[-1]["count"], 29)

    def test_oversized_line_is_dropped(self):
        path = self.tmp / "tiny.log"
        diagnostics = Diagnostics(path, max_bytes=64, backups=1)
        self.assertFalse(
            diagnostics.record("state", **{"from": "idle", "to": "pairing"})
        )
        self.assertFalse(path.exists())
        self.assertFalse(Path(f"{path}.1").exists())
        self.assertEqual(diagnostics.tail(), [])

    def test_thread_safe_concurrent_records(self):
        path = self.tmp / "threaded.log"
        diagnostics = Diagnostics(path, max_bytes=262144, backups=2)
        threads = []
        expected = set()

        def worker(number: int) -> None:
            for offset in range(50):
                value = number * 100 + offset
                expected.add(value)
                diagnostics.record(
                    "counter", count=value, duration_ms=offset, kind="wifi"
                )

        for number in range(8):
            thread = threading.Thread(target=worker, args=(number,))
            threads.append(thread)
            thread.start()
        for thread in threads:
            thread.join()

        written = _lines(path)
        self.assertEqual(len(written), 400)
        self.assertEqual({entry["count"] for entry in written}, expected)
        self.assertEqual(diagnostics.tail(100), written[-100:])

    def test_tail_skips_malformed_and_unsafe_disk_values(self):
        path = self.tmp / "receive.log"
        diagnostics = Diagnostics(path, max_bytes=262144, backups=2)
        diagnostics.record("state", **{"from": "idle", "to": "pairing"})
        with path.open("a", encoding="utf-8") as handle:
            handle.write("not json\n")
            handle.write('{"timestamp":"bad","event":"valid","count":1}\n')
            handle.write(
                '{"timestamp":"2026-12-24T00:00:00.000Z",'
                '"event":"https://evil.test","count":2}\n'
            )
            handle.write(
                json.dumps(
                    {
                        "timestamp": "2026-12-24T00:00:00.000Z",
                        "event": "state",
                        "from": "idle",
                        "to": "pairing",
                        "secret": "TOPSECRET",
                        "filename": "TOPSECRET.txt",
                        "ipv4": "192.168.1.77",
                        "count": 4,
                    }
                )
                + "\n"
            )
        with path.open("ab") as handle:
            handle.write(b"\xff\xfe\n")

        entries = diagnostics.tail(50)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["event"], "state")
        self.assertEqual(entries[1]["from"], "idle")
        self.assertEqual(entries[1]["ipv4"], "192.168.1.0/24")
        self.assertEqual(entries[1]["count"], 4)
        self.assertNotIn("secret", entries[1])
        self.assertNotIn("filename", entries[1])
        self.assertNotIn("TOPSECRET", json.dumps(entries))
        self.assertEqual(diagnostics.tail(0), [])
        self.assertEqual(diagnostics.tail(-1), [])
        self.assertEqual(diagnostics.tail(True), [])

    def test_tail_reads_max_16k_and_caps_limit(self):
        path = self.tmp / "large.log"
        diagnostics = Diagnostics(path, max_bytes=262144, backups=1)
        for index in range(260):
            self.assertTrue(diagnostics.record("transfer", count=index))
        raw_size = path.stat().st_size
        self.assertGreater(raw_size, 16 * 1024)
        entries = diagnostics.tail(500)
        self.assertLess(len(entries), 260)
        self.assertEqual(entries[-1]["count"], 259)
        self.assertEqual(
            [entry["count"] for entry in entries],
            list(range(260 - len(entries), 260)),
        )
        self.assertEqual(len(diagnostics.tail(5)), 5)
        self.assertEqual(
            [entry["count"] for entry in diagnostics.tail(5)],
            [255, 256, 257, 258, 259],
        )

    def test_tail_reads_recent_entries_across_rotation(self):
        path = self.tmp / "rotated.log"
        diagnostics = Diagnostics(path, max_bytes=260, backups=3)
        for index in range(14):
            self.assertTrue(diagnostics.record("transfer", count=index))
        entries = diagnostics.tail(50)
        counts = [entry["count"] for entry in entries]
        self.assertTrue(counts)
        self.assertEqual(counts[-1], 13)
        self.assertEqual(counts, sorted(counts))
        self.assertGreater(len(entries), 3)

    def test_errors_are_swallowed(self):
        blocker = self.tmp / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        blocked = Diagnostics(blocker / "receive.log")
        self.assertFalse(blocked.record("state", **{"from": "idle", "to": "idle"}))
        self.assertEqual(blocked.tail(), [])

        directory = self.tmp / "receive.log"
        directory.mkdir()
        as_directory = Diagnostics(directory)
        self.assertFalse(
            as_directory.record("state", **{"from": "idle", "to": "idle"})
        )
        self.assertEqual(as_directory.tail(), [])

        path = self.tmp / "io-error.log"
        diagnostics = Diagnostics(path)
        with patch("clipqr_receive.diaglog.os.open", side_effect=OSError("denied")):
            self.assertFalse(
                diagnostics.record("state", **{"from": "idle", "to": "starting"})
            )
        with patch(
            "clipqr_receive.diaglog.os.replace", side_effect=OSError("busy")
        ):
            small = Diagnostics(self.tmp / "rotate-error.log", max_bytes=160)
            for index in range(8):
                self.assertIsInstance(small.record("transfer", count=index), bool)
        self.assertTrue(diagnostics.record("state", **{"from": "idle", "to": "starting"}))
        with patch("clipqr_receive.diaglog.Path.open", side_effect=OSError("denied")):
            self.assertEqual(diagnostics.tail(), [])

    def test_symlink_target_is_not_followed(self):
        victim = self.tmp / "victim.txt"
        victim.write_text("untouched", encoding="utf-8")
        path = self.tmp / "receive.log"
        try:
            path.symlink_to(victim)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable")
        diagnostics = Diagnostics(path)
        self.assertFalse(diagnostics.record("state", **{"from": "idle", "to": "idle"}))
        self.assertEqual(victim.read_text(encoding="utf-8"), "untouched")
        self.assertEqual(diagnostics.tail(), [])

    def test_invalid_constructor_options_do_not_raise(self):
        path = self.tmp / "options.log"
        diagnostics = Diagnostics(path, max_bytes=0, backups=-5)
        self.assertEqual(diagnostics.max_bytes, 1)
        self.assertEqual(diagnostics.backups, 0)
        self.assertFalse(diagnostics.record("state", **{"from": "idle", "to": "idle"}))
        fallback = Diagnostics(path, max_bytes="bad", backups=True)
        self.assertGreater(fallback.max_bytes, 0)
        self.assertEqual(fallback.backups, 2)
        self.assertTrue(fallback.record("state", **{"from": "idle", "to": "idle"}))


if __name__ == "__main__":
    unittest.main()
