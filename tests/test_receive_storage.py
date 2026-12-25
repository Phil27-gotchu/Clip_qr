"""Windows integration tests for private receive staging and safe publication."""

import datetime
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clipqr_receive import storage
from clipqr_receive.validation import validate_content, validate_name


def png_bytes():
    # Signature and terminal IEND are the deliberately bounded checks used by
    # the receiver; the body remains inert and tiny for this storage test.
    return b"\x89PNG\r\n\x1a\n" + b"\0" * 32 + b"IEND\xaeB`\x82"


@unittest.skipUnless(os.name == "nt", "receive storage uses Windows APIs")
class ReceiveStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="clipqr-receive-test-",
            dir=Path(os.environ["LOCALAPPDATA"]) / "Temp",
        )
        self.downloads = Path(self.temp.name) / "Downloads"
        self.downloads.mkdir()
        self.today = datetime.date(2026, 12, 24)
        real_date = datetime.date

        class FixedDate(real_date):
            @classmethod
            def today(cls):
                return real_date(2026, 12, 24)

        self.date_patch = patch.object(storage._datetime, "date", FixedDate)
        self.mock_date = self.date_patch.start()
        self.known_patch = patch.object(storage, "_known_downloads", return_value=self.downloads)
        self.known_patch.start()
        # GetDriveTypeW is documented for a volume root, while the production
        # code currently passes the Known Downloads directory. Mock only this
        # policy probe so all directory, ACL, ADS, and rename APIs stay real.
        real_windll = storage.ctypes.WinDLL

        def fixed_volume_probe(name, *args, **kwargs):
            library = real_windll(name, *args, **kwargs)
            if name.casefold() != "kernel32":
                return library

            class KernelProxy:
                GetDriveTypeW = staticmethod(lambda _path: 3)

                def __getattr__(self, attribute):
                    return getattr(library, attribute)

            return KernelProxy()

        self.drive_patch = patch.object(storage.ctypes, "WinDLL", fixed_volume_probe)
        self.drive_patch.start()
        self.store = storage.Store()

    def tearDown(self):
        self.store.close()
        self.known_patch.stop()
        self.drive_patch.stop()
        self.date_patch.stop()
        self.temp.cleanup()

    def publish(self, rename):
        return rename()

    def stage_png(self, name="image.png", data=None):
        data = png_bytes() if data is None else data
        staged = self.store.begin(name, len(data))
        staged.write(data)
        return staged, data

    def test_stages_under_private_date_folder_and_applies_protected_acl(self):
        self.assertEqual(self.store.folder, self.downloads / "ClipQR" / "2026-12-24")
        self.assertTrue(self.store._stage_dir.is_dir())
        self.assertEqual(self.store._stage_dir.parent, self.store.folder)
        result = subprocess.run(
            ["icacls", str(self.store._stage_dir)],
            capture_output=True, text=True, check=True, timeout=10,
        )
        output = result.stdout.casefold()
        self.assertIn("(oi)(ci)(f)", output)
        self.assertNotIn("everyone:", output)
        self.assertNotIn("authenticated users:", output)

    def test_commit_atomically_publishes_with_motw_and_preserves_bytes(self):
        staged, payload = self.stage_png()
        self.assertTrue(staged.path.is_file())
        final = staged.commit(self.publish)
        self.assertEqual(final.read_bytes(), payload)
        self.assertEqual(final.parent, self.store.folder)
        self.assertFalse(staged.path.exists())
        self.assertEqual(
            Path(str(final) + ":Zone.Identifier").read_bytes(),
            b"[ZoneTransfer]\r\nZoneId=3\r\n",
        )

    def test_no_overwrite_collision_fails_and_cleans_staging(self):
        staged, _ = self.stage_png("same.png")
        # Force the generated destination name to collide without altering any
        # user data: this destination was created inside our private temp root.
        destination = self.store.folder / f"{staged.path.stem[7:]}-same.png"
        destination.write_bytes(b"existing")
        with self.assertRaises(OSError):
            staged.commit(self.publish)
        self.assertEqual(destination.read_bytes(), b"existing")
        self.assertFalse(staged.path.exists())
        self.assertEqual(list(self.store._stages), [])

    def test_bad_content_and_incomplete_or_oversized_writes_fail_closed(self):
        staged = self.store.begin("image.png", 4)
        staged.write(b"nope")
        with self.assertRaises(ValueError):
            staged.commit(self.publish)
        self.assertFalse(staged.path.exists())

        staged = self.store.begin("image.png", len(png_bytes()))
        with self.assertRaises(ValueError):
            staged.commit(self.publish)
        with self.assertRaises(ValueError):
            staged.write(b"x" * (len(png_bytes()) + 1))
        staged.abort()

    def test_publish_callback_must_perform_exactly_one_atomic_rename(self):
        staged, _ = self.stage_png()
        with self.assertRaises(PermissionError):
            staged.commit(lambda rename: staged._store.folder / "pretend.png")
        self.assertFalse(staged.path.exists())

        staged, _ = self.stage_png()
        with self.assertRaises(PermissionError):
            staged.commit(lambda rename: (rename(), rename())[0])
        self.assertFalse(staged.path.exists())

    def test_store_close_revokes_stages_and_removes_partial_files(self):
        staged, _ = self.stage_png()
        self.assertTrue(staged.path.exists())
        self.store.close()
        self.assertFalse(staged.path.exists())
        with self.assertRaises(OSError):
            self.store.begin("later.png", 1)
        with self.assertRaises(OSError):
            staged.write(b"x")

    def test_size_validation_and_disk_reservation(self):
        for value in (-1, 1.0, True, 5 * 1024**3 + 1):
            with self.subTest(size=value), self.assertRaises(ValueError):
                self.store.check(value)
        with patch.object(
            storage.shutil,
            "disk_usage",
            return_value=shutil._ntuple_diskusage(
                12 * 1024**3, 2 * 1024**3, 10 * 1024**3
            ),
        ):
            # Store.check reserves aggregate batch capacity (up to 5 GiB),
            # while Store.begin enforces the stricter per-file 2 GiB ceiling.
            self.store.check(3 * 1024**3)
            with self.assertRaises(ValueError):
                self.store.begin("large.png", 2 * 1024**3 + 1)
        with self.assertRaises(ValueError):
            self.store.begin("empty.png", 0)
        with (
            patch.object(
                storage.shutil,
                "disk_usage",
                return_value=shutil._ntuple_diskusage(10, 1, 1),
            ),
            self.assertRaisesRegex(OSError, "free space"),
        ):
            self.store.check(1)

    def test_cleanup_visits_previous_date_staging_without_removing_unrelated_files(self):
        previous = self.downloads / "ClipQR" / "2026-12-23"
        stage_dir = previous / ".clipqr-staging"
        stage_dir.mkdir(parents=True)
        storage._private_directory(stage_dir)

        stale = stage_dir / f"{storage._STAGE_PREFIX}{'a' * 32}.part"
        stale.write_bytes(b"old partial")
        old = datetime.datetime.now().timestamp() - 8 * 86400
        os.utime(stale, (old, old))

        recent = stage_dir / f"{storage._STAGE_PREFIX}{'b' * 32}.part"
        recent.write_bytes(b"recent partial")
        unrelated = stage_dir / "notes.txt"
        unrelated.write_bytes(b"keep this")
        outside = previous / "received.png"
        outside.write_bytes(png_bytes())

        self.store._cleanup_stale()

        self.assertFalse(stale.exists())
        self.assertEqual(recent.read_bytes(), b"recent partial")
        self.assertEqual(unrelated.read_bytes(), b"keep this")
        self.assertEqual(outside.read_bytes(), png_bytes())

    def test_rejects_hostile_paths_and_ambiguous_or_active_names(self):
        for name in ("../a.png", r"..\a.png", "C:\\a.png", ".secret.png", "two.part.png",
                     "CON.txt", "active.js", "script.js.png", "trailing.png."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_name(name)
        with self.assertRaises(ValueError):
            self.store.begin("../outside.png", len(png_bytes()))

    def test_validation_rejects_signature_mismatch_active_text_and_archives(self):
        cases = (
            ("photo.png", b"not a png"),
            ("page.txt", b"<!DOCTYPE html><script>alert(1)</script>"),
            ("archive.zip", b"PK\x03\x04"),
            ("wrong.jpg", b"\xff\xd8\xff" + b"x" * 128),
        )
        for name, data in cases:
            path = self.store._stage_dir / f"validation-{name.replace('.', '-')}"
            path.write_bytes(data)
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_content(path, name)

    def test_stale_regular_part_cleanup_is_bounded_and_does_not_follow_links(self):
        stale = self.store._stage_dir / f"{storage._STAGE_PREFIX}{'c' * 32}.part"
        stale.write_bytes(b"partial")
        old = datetime.datetime.now().timestamp() - 8 * 86400
        os.utime(stale, (old, old))
        self.store._cleanup_stale()
        self.assertFalse(stale.exists())

        outside = self.downloads / "outside.part"
        outside.write_bytes(b"keep")
        link = self.store._stage_dir / "clipqr-link.part"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlink creation is not permitted by this Windows account")
        self.store._cleanup_stale()
        self.assertEqual(outside.read_bytes(), b"keep")

    def test_pdf_hex_names_rejected_and_clean_pdf_accepted(self):
        import io

        from clipqr_receive.validation import _check_pdf

        for bad in (b"%PDF-1.4\n/#4aS (alert)\n%%EOF", b"%PDF-1.4\n/#4aavaScript\n%%EOF", b"%PDF-1.4\n/Open#41ction\n%%EOF"):
            with self.assertRaises(ValueError):
                _check_pdf(io.BytesIO(bad))
        _check_pdf(io.BytesIO(b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF"))

    def test_rtf_dangerous_controls_rejected_and_benign_fldinst_accepted(self):
        import io

        from clipqr_receive.validation import _check_rtf

        for bad in (
            b"{\\rtf1\\ansi \\objclass Foo}",
            b"{\\rtf1\\ansi \\objocx}",
            b"{\\rtf1\\ansi \\template evil}",
            b"{\\rtf1\\ansi {\\field{\\*\\fldinst DDEAUTO cmd}}}",
            b"{\\rtf1\\ansi {\\field{\\*\\fldinst INCLUDEPICTURE x}}}",
        ):
            with self.assertRaises(ValueError):
                _check_rtf(io.BytesIO(bad), len(bad))
        good = b"{\\rtf1\\ansi {\\field{\\*\\fldinst PAGE}} hello}"
        _check_rtf(io.BytesIO(good), len(good))

    def test_pdf_objstm_streaming_inspection_policy(self):
        import io
        import zlib
        from pathlib import Path

        from clipqr_receive.validation import _check_pdf, validate_content

        def make_objstm(raw: bytes, filt: bytes = b"/FlateDecode", compress: bool = True) -> bytes:
            body = zlib.compress(raw) if compress else raw
            return (
                b"%PDF-1.5\n1 0 obj\n<< /Type /ObjStm /N 1 /First 5 /Filter "
                + filt
                + b" /Length "
                + str(len(body)).encode()
                + b" >>\nstream\n"
                + body
                + b"\nendstream\nendobj\n%%EOF"
            )

        # Clean /ObjStm accepted
        _check_pdf(io.BytesIO(make_objstm(b"2 0 << /Type /Font >>")))

        # Active JS hex-escaped inside /ObjStm rejected
        with self.assertRaises(ValueError):
            _check_pdf(io.BytesIO(make_objstm(b"2 0 << /#4aS (alert) >>")))

        # Oversize (> 4 MiB inflated) rejected while inflating
        with self.assertRaisesRegex(ValueError, "oversized"):
            _check_pdf(io.BytesIO(make_objstm(b"A" * (4 * 1024 * 1024 + 1024))))

        # High ratio on > 1 MiB stream rejected
        with self.assertRaisesRegex(ValueError, "suspiciously compressed"):
            _check_pdf(io.BytesIO(make_objstm(b"A" * (2 * 1024 * 1024))))

        # High ratio on < 1 MiB stream accepted
        _check_pdf(io.BytesIO(make_objstm(b"A" * (512 * 1024))))

        # Too many /ObjStm streams (> 1024) rejected
        small_stm = (
            b"1 0 obj << /Type /ObjStm /Filter /FlateDecode >> stream\n"
            + zlib.compress(b"ok")
            + b"\nendstream endobj\n"
        )
        with self.assertRaisesRegex(ValueError, "too many"):
            _check_pdf(io.BytesIO(b"%PDF-1.5\n" + small_stm * 1025 + b"%%EOF"))

        # Malformed deflate rejected
        with self.assertRaisesRegex(ValueError, "corrupted"):
            _check_pdf(io.BytesIO(make_objstm(b"not-valid-zlib", compress=False)))

        # Unsupported filter accepted with warning
        with self.assertLogs("clipqr_receive.validation", level="WARNING") as logs:
            _check_pdf(io.BytesIO(make_objstm(b"abc", filt=b"/ASCII85Decode", compress=False)))
        self.assertTrue(any("unsupported filter" in m for m in logs.output))

        # Encrypted PDF accepted with warning
        with self.assertLogs("clipqr_receive.validation", level="WARNING") as logs:
            _check_pdf(io.BytesIO(b"%PDF-1.5\n1 0 obj << /Encrypt 2 0 R >> endobj\n%%EOF"))
        self.assertTrue(any("encrypted" in m for m in logs.output))

        # Hex-escaped /Obj#53tm and /Filter /Flate#44ecode must still be inspected
        hex_bypass = (
            b"%PDF-1.5\n1 0 obj\n<< /Type /Obj#53tm /Filter /Flate#44ecode >>\nstream\n"
            + zlib.compress(b"2 0 << /#4aS (alert) >>")
            + b"\nendstream\nendobj\n%%EOF"
        )
        with self.assertRaises(ValueError):
            _check_pdf(io.BytesIO(hex_bypass))

        # Nested << /DecodeParms << ... >> >> /ObjStm must still be inspected
        nested_dict = (
            b"%PDF-1.5\n1 0 obj\n<< /Type /ObjStm /DecodeParms << /Predictor 12 /Columns 4 >> /Filter /FlateDecode >>\nstream\n"
            + zlib.compress(b"2 0 << /JavaScript (alert) >>")
            + b"\nendstream\nendobj\n%%EOF"
        )
        with self.assertRaises(ValueError):
            _check_pdf(io.BytesIO(nested_dict))

        # 1 MiB repeated '<<' must finish quickly with zero ReDoS
        import time
        t0 = time.perf_counter()
        _check_pdf(io.BytesIO(b"%PDF-1.7\n/ObjStm\n" + b"<<" * 500_000 + b"\n%%EOF"))
        self.assertLess(time.perf_counter() - t0, 1.0)

        # RTF \fldinst with >64-byte gap before DDEAUTO must be rejected
        from clipqr_receive.validation import _check_rtf
        wide_rtf = b"{\\rtf1\\ansi {\\field{\\*\\fldinst " + (b"\\f0\\fs24\\lang1033 " * 6) + b"DDEAUTO cmd}}}"
        with self.assertRaises(ValueError):
            _check_rtf(io.BytesIO(wide_rtf), len(wide_rtf))

        # Real workspace PDFs pass
        for name in (
            "Gent_1958_Indentation_Hardness_and_Youngs_Modulus.pdf",
            "Gent_1958_Indentation_Hardness_and_Youngs_Modulus_enhanced.pdf",
        ):
            p = Path(name)
            if p.is_file():
                validate_content(p, name)


if __name__ == "__main__":
    unittest.main()
