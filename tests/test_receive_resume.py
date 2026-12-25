"""Protocol v2 resume semantics for the receive transfer orchestrator."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from clipqr_receive.transfer import Transfer


def png_bytes(size: int = 80) -> bytes:
    header = b"\x89PNG\r\n\x1a\n"
    trailer = b"IEND\xaeB`\x82"
    return header + b"\0" * (size - len(header) - len(trailer)) + trailer


def message(**fields):
    return json.dumps(fields, separators=(",", ":"))


class ResumeStage:
    def __init__(self, store, name, size):
        self.store = store
        self.name = name
        self.size = size
        self.data = bytearray()
        self.active = True

    @property
    def path(self):
        return self.store.root / f"{self.name}.part"

    def write(self, data):
        if not self.active or len(self.data) + len(data) > self.size:
            raise ValueError("invalid staged write")
        self.data.extend(data)
        self.path.write_bytes(self.data)

    def commit(self, publish):
        if len(self.data) != self.size:
            raise ValueError("incomplete staged write")
        destination = self.store.root / f"received-{self.name}"

        def rename():
            self.path.replace(destination)
            return destination

        result = publish(rename)
        self.active = False
        return result

    def abort(self):
        self.active = False
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class ResumeStore:
    def __init__(self, root):
        self.root = root
        self.stages = []

    def check(self, size):
        if not 0 < size <= 2 * 1024**3:
            raise ValueError("invalid size")

    def begin(self, name, size):
        stage = ResumeStage(self, name, size)
        self.stages.append(stage)
        return stage


class ResumeTransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clipqr-resume-test-")
        self.store = ResumeStore(Path(self.temp.name))
        self.sent = []
        self.events = []
        self.transfer = Transfer(
            self.store, lambda rename: rename(), self.emit, self.sent.append
        )

    def tearDown(self):
        self.transfer.close()
        self.temp.cleanup()

    def emit(self, event, payload):
        self.events.append((event, payload))

    def start(self, files=None, batch_id="a" * 32):
        files = files or [{"id": "b" * 32, "name": "image.png", "size": 80}]
        self.transfer.handle(message(op="batch", id=batch_id, files=files))

    def test_resume_after_interruption_returns_committed_prefix_and_continues(self):
        data = png_bytes(80)
        file_id = "b" * 32
        self.start()
        self.assertEqual(self.sent[-1], {"op": "accept", "id": file_id, "offset": 0})
        self.transfer.handle(data[:32])
        stage = self.store.stages[0]
        self.assertTrue(stage.active)

        # Link drops while the phone has sent 50 bytes but the PC committed 32.
        self.transfer.handle(message(op="resume", id=file_id, offset=50))
        expected_prefix = hashlib.sha256(data[:32]).hexdigest()
        self.assertEqual(self.sent[-1], {
            "op": "accept", "id": file_id, "offset": 32,
            "prefix_sha256": expected_prefix,
        })
        self.assertEqual(bytes(stage.data), data[:32])

        self.transfer.handle(data[32:])
        self.transfer.handle(message(
            op="finish", id=file_id, sha256=hashlib.sha256(data).hexdigest()
        ))
        self.assertFalse(self.transfer.active)
        self.assertFalse(stage.active)
        items = [payload for event, payload in self.events if event == "item"]
        self.assertEqual(len(items), 1)
        self.assertEqual(Path(items[0]["value"]).read_bytes(), data)
        self.assertEqual(self.sent[-1], {"op": "done", "id": "a" * 32})

    def test_resume_with_zero_received_reports_empty_prefix(self):
        file_id = "b" * 32
        self.start()
        self.transfer.handle(message(op="resume", id=file_id, offset=20))
        self.assertEqual(
            self.sent[-1]["prefix_sha256"],
            hashlib.sha256(b"").hexdigest(),
        )
        self.assertEqual(self.sent[-1]["offset"], 0)

    def test_resume_rejects_inconsistent_offset_and_wrong_file(self):
        data = png_bytes(80)
        file_id = "b" * 32
        self.start()
        self.transfer.handle(data[:20])
        self.transfer.handle(message(op="resume", id="c" * 32, offset=20))
        self.assertFalse(self.transfer.active)
        self.assertFalse(self.store.stages[0].active)
        self.assertEqual(self.sent[-1]["op"], "error")

        self.transfer = Transfer(
            self.store, lambda rename: rename(), self.emit, self.sent.append
        )
        self.start(batch_id="d" * 32)
        self.transfer.handle(data[:20])
        self.transfer.handle(message(op="resume", id=file_id, offset=10))
        self.assertFalse(self.transfer.active)
        self.assertFalse(self.store.stages[1].active)
        self.assertEqual(self.sent[-1]["op"], "error")

    def test_resume_after_saved_file_is_idempotent_and_advances_batch(self):
        first = png_bytes(64)
        second = png_bytes(96)
        first_id, second_id, batch_id = "b" * 32, "c" * 32, "a" * 32
        self.start([
            {"id": first_id, "name": "one.png", "size": len(first)},
            {"id": second_id, "name": "two.png", "size": len(second)},
        ])
        self.transfer.handle(first)
        self.transfer.handle(message(
            op="finish", id=first_id, sha256=hashlib.sha256(first).hexdigest()
        ))
        # PC has already acknowledged saved + accept for the second file over
        # the dead link; the phone re-asks for the first file.
        sent_before = len(self.sent)
        self.transfer.handle(message(op="resume", id=first_id, offset=len(first)))
        self.assertEqual(self.sent[sent_before:], [{"op": "saved", "id": first_id}])

        self.transfer.handle(message(op="resume", id=second_id, offset=0))
        self.assertEqual(self.sent[-1], {
            "op": "accept", "id": second_id, "offset": 0,
            "prefix_sha256": hashlib.sha256(b"").hexdigest(),
        })
        self.transfer.handle(second)
        self.transfer.handle(message(
            op="finish", id=second_id, sha256=hashlib.sha256(second).hexdigest()
        ))
        self.assertEqual(self.sent[-1], {"op": "done", "id": batch_id})
        items = [payload for event, payload in self.events if event == "item"]
        self.assertEqual(len(items), 2)

        # If the final done packet was lost, a saved-file resume re-sends it
        # without emitting or committing a duplicate.
        self.transfer.handle(message(op="resume", id=second_id, offset=len(second)))
        self.assertEqual(self.sent[-2:], [
            {"op": "saved", "id": second_id},
            {"op": "done", "id": batch_id},
        ])
        self.assertEqual(len([payload for e, payload in self.events if e == "item"]), 2)

    def test_cancel_and_close_still_abort_preserved_part(self):
        data = png_bytes(80)
        self.start()
        self.transfer.handle(data[:30])
        self.assertTrue(self.store.stages[0].path.is_file())
        self.transfer.handle(message(op="cancel", id="a" * 32))
        self.assertFalse(self.store.stages[0].active)
        self.assertFalse(self.store.stages[0].path.exists())
        self.assertEqual(self.sent[-1], {"op": "cancel", "id": "a" * 32})


if __name__ == "__main__":
    unittest.main()
