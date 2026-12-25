"""Offline regression tests for ClipQR's online sharing entry points."""

import contextlib
import importlib.machinery
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "clipqr"
LOADER = importlib.machinery.SourceFileLoader("clipqr_under_test", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
clipqr = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(clipqr)

# Keep the real script entry point but make an unintended connection a test
# failure, even if a future regression tries to upload on invalid input.
OFFLINE_ENTRY = """\
import runpy
import sys

def offline(event, args):
    if event.startswith("socket.") or event == "subprocess.Popen":
        raise AssertionError(f"CLI attempted {event}")

sys.addaudithook(offline)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class CliProcessTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-c", OFFLINE_ENTRY, str(SCRIPT), *args],
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def assert_rejection(self, args, expected):
        result = self.run_cli(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("unrecognized arguments", result.stderr)
        self.assertRegex(result.stderr.lower(), expected)

    def test_help_advertises_online_option(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--online", result.stdout)

    def test_online_rejects_positional_text_explicit_text_and_wifi(self):
        cases = (
            (("--online", "not a file"), r"file"),
            (("--online", "--text", "hello"), r"--text|file"),
            (("--online", "--wifi"), r"--wifi|file"),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                self.assert_rejection(args, expected)

    def test_online_rejects_missing_file_and_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "missing.bin")
            self.assert_rejection(("--online", "--file", missing), r"not found|does not exist")
            self.assert_rejection(("--online", directory), r"folder|directory|regular file")

    def test_existing_text_mode_still_prints_qr(self):
        result = self.run_cli("--text", "offline QR")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, "[█▀▄]")
        self.assertEqual(result.stdout.splitlines()[-1], "offline QR")


class CliDispatchTests(unittest.TestCase):
    payload = b"deterministic upload fixture\n\x00\xff"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "copy sample.txt"
        self.path.write_bytes(self.payload)
        for patcher in (
            patch.object(clipqr, "configure_stdio"),
            patch.object(
                clipqr,
                "HTTPSConnection",
                side_effect=AssertionError("Tests must never open an HTTPS connection"),
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = clipqr.main(list(args))
        return result, stdout.getvalue(), stderr.getvalue()

    def test_clipboard_text_cannot_be_uploaded(self):
        with patch.object(clipqr, "clipboard_payload", return_value=("text", "keep local")):
            status, stdout, stderr = self.run_main("--online")
        self.assertNotEqual(status, 0)
        self.assertEqual(stdout, "")
        self.assertIn("file", stderr.lower())

    def test_positional_flag_and_clipboard_files_still_default_to_lan(self):
        for args in ((str(self.path),), ("--file", str(self.path)), ()):
            with self.subTest(args=args):
                with (
                    patch.object(clipqr, "clipboard_payload", return_value=("file", self.path)),
                    patch.object(clipqr, "share_file", return_value=0) as lan,
                ):
                    status, _, stderr = self.run_main(*args)
                self.assertEqual(status, 0, stderr)
                lan.assert_called_once_with(self.path)

    def assert_multipart_file(self, headers, body, field):
        self.assertEqual(int(headers["Content-Length"]), len(body))
        boundary = headers["Content-Type"].split("boundary=", 1)[1].encode("ascii")
        self.assertTrue(body.startswith(b"--" + boundary + b"\r\n"))
        self.assertTrue(body.endswith(b"\r\n--" + boundary + b"--\r\n"))
        disposition = f'name="{field}"; filename="{self.path.name}"'.encode()
        self.assertIn(disposition, body)
        self.assertIn(b"\r\n\r\n" + self.payload + b"\r\n", body)

    def test_explicit_online_file_sources_produce_first_success_url_and_qr(self):
        replies = {
            ("frisk.page", "/api/files/upload"):
                b'{"job_id":"test-job","status":"queued"}',
            ("frisk.page", "/api/files/upload-jobs/test-job"):
                b'{"job_id":"test-job","status":"completed",'
                b'"upload":{"file_url":"https://frisk.page/f/test123"}}',
        }
        args_cases = (
            ("--online", str(self.path)),
            ("--file", str(self.path), "--online"),
            ("--online",),
        )
        for args in args_cases:
            with self.subTest(args=args):
                requests = []

                def request(host, path, *, headers=None, body=None, **_options):
                    requests.append((host, path))
                    if body is not None:
                        self.assert_multipart_file(headers, b"".join(body), "file")
                    return replies[host, path]

                with (
                    patch.object(clipqr, "online_request", side_effect=request),
                    patch.object(clipqr.time, "sleep"),
                    patch.object(clipqr, "clipboard_payload", return_value=("file", self.path)),
                    patch.object(clipqr, "share_file") as lan,
                ):
                    status, stdout, stderr = self.run_main(*args)
                lan.assert_not_called()
                self.assertEqual(status, 0, stderr)
                self.assertEqual(requests, list(replies))
                self.assertRegex(stdout, "[█▀▄]")
                self.assertIn("https://frisk.page/f/test123", stdout)
                self.assertIn("Provider: Frisk", stdout)

    def test_failover_tries_full_chain_and_replays_the_entire_file(self):
        replies = {
            ("frisk.page", "/api/files/upload"): ("file", b'<html>unavailable</html>'),
            ("api.gofile.io", "/servers"): (None,
                b'{"status":"ok","data":{"servers":[{"name":"store7"}]}}'),
            ("store7.gofile.io", "/uploadfile"): ("file",
                b'{"status":"ok","data":{"downloadPage":"https://wrong.invalid/d/bad"}}'),
            ("catbox.moe", "/user/api.php"): ("fileToUpload", b"maintenance"),
            ("qu.ax", "/upload"): ("files[]",
                b'{"success":true,"files":[{"url":"https://qu.ax/image.txt?unexpected=1"}]}'),
            ("share.cyx.su", "/"): ("file", b'{"status":"chunk_ok"}'),
            ("tmpfiles.org", "/api/v1/upload"): ("file", b'{"status":"error"}'),
            ("stow.im", "/"): ("file", b'{"success":false}'),
            ("616169.xyz", "/"): ("file",
                b'{"success":true,"results":[{"success":true,"url":"https://616169.xyz/test.txt"}]}'),
        }
        requests = []

        def request(host, path, *, headers=None, body=None, **_options):
            requests.append((host, path))
            field, response = replies[host, path]
            if field is None:
                self.assertIsNone(body)
            else:
                self.assert_multipart_file(headers, b"".join(body), field)
            return response

        with patch.object(clipqr, "online_request", side_effect=request):
            status, stdout, stderr = self.run_main("--online", str(self.path))

        self.assertEqual(status, 0, stderr)
        self.assertEqual(requests, list(replies))
        self.assertIn("https://616169.xyz/test.txt", stdout)
        self.assertIn("Provider: 616169.xyz", stdout)
        self.assertNotIn("wrong.invalid", stdout + stderr)

    def test_exhausted_chain_reports_error_without_qr(self):
        with patch.object(clipqr, "online_request", return_value=b"not an upload response"):
            status, stdout, stderr = self.run_main("--online", str(self.path))
        self.assertNotEqual(status, 0)
        self.assertEqual(stdout, "")
        self.assertIn("failed", stderr.lower())

    def test_interrupt_stops_the_chain_without_a_qr(self):
        with patch.object(clipqr, "online_request", side_effect=KeyboardInterrupt) as request:
            status, stdout, stderr = self.run_main("--online", str(self.path))

        self.assertEqual(status, 130)
        self.assertEqual(stdout, "")
        self.assertIn("canceled", stderr.lower())
        request.assert_called_once()

    def test_file_change_stops_the_chain_without_a_qr(self):
        def request(_host, _path, *, body, **_options):
            next(body)
            self.path.write_bytes(b"changed")
            return b"".join(body)

        with patch.object(clipqr, "online_request", side_effect=request) as network:
            status, stdout, stderr = self.run_main("--online", str(self.path))

        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertIn("file changed", stderr.lower())
        network.assert_called_once()


class ProviderLimitTests(unittest.TestCase):
    def test_catbox_accepts_share_url_with_or_without_extension(self):
        upload = Mock()
        upload.post.return_value = b"https://files.catbox.moe/abc123\n"
        self.assertEqual(clipqr.upload_catbox(upload), "https://files.catbox.moe/abc123")
        upload.post.return_value = b"https://files.catbox.moe/abc123.txt\n"
        self.assertEqual(clipqr.upload_catbox(upload), "https://files.catbox.moe/abc123.txt")
        upload.post.return_value = b"https://files.catbox.moe/abc123/extra"
        with self.assertRaises(clipqr.OnlineProviderError):
            clipqr.upload_catbox(upload)

    def test_chain_order_and_exact_size_boundaries(self):
        expected = [
            ("Frisk", 2_000_000_000),
            ("Gofile", 1_000_000_000),
            ("Catbox", 200_000_000),
            ("qu.ax", 256_000_000),
            ("CYX", 125 * 1024 * 1024),
            ("Tmpfiles", 100_000_000),
            ("Stow", 110 * 1024 * 1024),
            ("616169.xyz", 50_000_000),
        ]
        self.assertEqual([(name, limit) for name, limit, *_ in clipqr.ONLINE_PROVIDERS], expected)
        for provider, limit in expected:
            with self.subTest(provider=provider):
                self.assertIsNone(clipqr.online_provider_skip(provider, limit, "file.txt", limit))
                self.assertIsNotNone(clipqr.online_provider_skip(provider, limit, "file.txt", limit + 1))

    def test_filename_filters_case_insensitively(self):
        self.assertIsNone(clipqr.online_provider_skip("Catbox", 200_000_000, "file.GIF", 20_000_000))
        self.assertIsNotNone(clipqr.online_provider_skip("Catbox", 200_000_000, "file.GIF", 20_000_001))
        self.assertIsNotNone(clipqr.online_provider_skip("Catbox", 200_000_000, "tool.EXE", 123))
        self.assertIsNone(clipqr.online_provider_skip("qu.ax", 256_000_000, "archive.TAR.GZ", 123))
        self.assertIsNotNone(clipqr.online_provider_skip("qu.ax", 256_000_000, "file.bin", 123))

    def test_cyx_makes_ordered_50_mib_chunks_without_large_fixture(self):
        size = 125 * 1024 * 1024
        upload = Mock(size=size)
        upload.name = "archive.zip"
        upload.post.side_effect = [
            b'{"status":"chunk_ok"}',
            b'{"status":"chunk_ok"}',
            b'{"status":"success","url":"https://share.cyx.su/test.zip"}',
        ]

        self.assertEqual(clipqr.upload_cyx(upload), "https://share.cyx.su/test.zip")

        calls = upload.post.call_args_list
        self.assertEqual([call.args for call in calls], [("share.cyx.su", "/")] * 3)
        self.assertEqual([call.kwargs["length"] for call in calls],
                         [50 * 1024 * 1024, 50 * 1024 * 1024, 25 * 1024 * 1024])
        fields = [call.kwargs["fields"] for call in calls]
        self.assertEqual([field["chunk_index"] for field in fields], ["0", "1", "2"])
        self.assertEqual({field["total_chunks"] for field in fields}, {"3"})
        self.assertEqual({field["original_name"] for field in fields}, {"archive.zip"})
        self.assertEqual(len({field["upload_id"] for field in fields}), 1)

    def test_stow_makes_ordered_25_mib_chunks_with_published_form_fields(self):
        chunk_size = 25 * 1024 * 1024
        upload = Mock(size=2 * chunk_size + 13)
        upload.name = "archive.zip"
        upload.post.side_effect = [
            b'{"chunk_received":true}',
            b'{"chunk_received":true}',
            b'{"success":true,"results":[{"success":true,"url":"https://stow.im/test.zip"}]}',
        ]

        self.assertEqual(clipqr.upload_stow(upload), "https://stow.im/test.zip")

        calls = upload.post.call_args_list
        self.assertEqual([call.args for call in calls], [("stow.im", "/")] * 3)
        self.assertEqual([call.kwargs["length"] for call in calls], [chunk_size, chunk_size, 13])
        upload_id = calls[0].kwargs["fields"]["upload_id"]
        self.assertTrue(upload_id)
        for index, call in enumerate(calls):
            self.assertEqual(call.kwargs["fields"], {
                "filename": "archive.zip",
                "chunked": "true",
                "upload_id": upload_id,
                "chunk_index": str(index),
                "total_chunks": "3",
                "formatted": "true",
                "keep_filename": "false",
            })


if __name__ == "__main__":
    unittest.main()
