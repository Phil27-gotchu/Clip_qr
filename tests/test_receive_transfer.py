"""Windows integration tests for receive protocol orchestration."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from clipqr_receive.transfer import Transfer


def png_bytes():
    return b"\x89PNG\r\n\x1a\n" + b"\0" * 32 + b"IEND\xaeB`\x82"


def message(**fields):
    return json.dumps(fields, separators=(",", ":"))


class MemoryStage:
    def __init__(self, store, name, size):
        self.store = store
        self.name = name
        self.size = size
        self.data = bytearray()
        self.active = True

    def write(self, data):
        if not self.active or len(self.data) + len(data) > self.size:
            raise ValueError("invalid staged write")
        self.data.extend(data)

    def commit(self, publish):
        if len(self.data) != self.size:
            raise ValueError("incomplete staged write")
        staged_path = self.store.root / f".{len(self.store.stages)}.part"
        staged_path.write_bytes(self.data)
        destination = self.store.root / f"received-{self.name}"

        def rename():
            staged_path.replace(destination)
            return destination

        result = publish(rename)
        self.active = False
        return result

    def abort(self):
        self.active = False


class MemoryStore:
    """Isolate transfer state-machine tests from the Windows Store API."""

    def __init__(self, root):
        self.root = root
        self.stages = []

    def check(self, size):
        if not 0 < size <= 2 * 1024**3:
            raise ValueError("invalid size")

    def begin(self, name, size):
        stage = MemoryStage(self, name, size)
        self.stages.append(stage)
        return stage


class ReceiveTransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clipqr-transfer-test-")
        self.store = MemoryStore(Path(self.temp.name))
        self.sent = []
        self.events = []
        self.transfer = Transfer(self.store, lambda rename: rename(), self.emit, self.sent.append)

    def tearDown(self):
        self.transfer.close()
        self.temp.cleanup()

    def emit(self, event, payload):
        self.events.append((event, payload))

    def begin(self, files=None, batch_id="a" * 32):
        files = files or [{"id": "b" * 32, "name": "image.png", "size": len(png_bytes())}]
        self.transfer.handle(message(op="batch", id=batch_id, files=files))

    def assert_no_active_stages(self):
        self.assertFalse(any(stage.active for stage in self.store.stages))

    def finish_png(self, data=None, file_id="b" * 32):
        data = png_bytes() if data is None else data
        self.transfer.handle(data)
        self.transfer.handle(message(op="finish", id=file_id, sha256=hashlib.sha256(data).hexdigest()))

    def test_successful_transfer_verifies_commits_and_reports_in_protocol_order(self):
        data = png_bytes()
        self.begin()
        self.assertEqual(self.sent[-1], {"op": "accept", "id": "b" * 32, "offset": 0})
        self.finish_png(data)
        self.assertFalse(self.transfer.active)
        operations = [item.get("op") for item in self.sent]
        self.assertEqual(operations, ["accept", "saved", "done"])
        received = [payload for event, payload in self.events if event == "item"]
        self.assertEqual(len(received), 1)
        final = Path(received[0]["value"])
        self.assertEqual(final.read_bytes(), data)
        self.assertFalse(any(stage.active for stage in self.store.stages))

    def test_rejects_wrong_message_order_chunk_size_and_declared_length(self):
        self.transfer.handle(b"orphan")
        self.assertEqual(self.sent[-1]["op"], "error")
        self.assertFalse(self.transfer.active)

        self.begin()
        self.transfer.handle(b"x" * (16 * 1024 + 1))
        self.assertFalse(self.transfer.active)
        self.assert_no_active_stages()
        self.assertEqual(self.sent[-1]["op"], "error")

        self.begin()
        self.transfer.handle(png_bytes() + b"x")
        self.assertFalse(self.transfer.active)

    def test_rejects_filename_size_type_and_batch_quota_limits(self):
        invalid = [
            [{"id": "b" * 32, "name": "../bad.png", "size": 1}],
            [{"id": "b" * 32, "name": "bad.exe", "size": 1}],
            [{"id": "b" * 32, "name": "image.png", "size": True}],
            [{"id": "b" * 32, "name": "image.png", "size": 2 * 1024**3 + 1}],
        ]
        for files in invalid:
            self.transfer = Transfer(self.store, lambda rename: rename(), self.emit, self.sent.append)
            self.begin(files=files)
            self.assertFalse(self.transfer.active)
            self.assertEqual(self.sent[-1]["op"], "error")

        self.transfer = Transfer(self.store, lambda rename: rename(), self.emit, self.sent.append)
        files = [
            {"id": f"{index + 2:032x}", "name": f"f{index}.png", "size": 2 * 1024**3}
            for index in range(3)
        ]
        self.begin(files=files)
        self.assertFalse(self.transfer.active)
        self.assertEqual(self.sent[-1]["op"], "error")

    def test_rejects_out_of_order_finish_wrong_id_and_duplicate_json_keys(self):
        self.transfer.handle(message(op="finish", id="b" * 32, sha256="0" * 64))
        self.assertEqual(self.sent[-1]["op"], "error")

        self.transfer = Transfer(self.store, lambda rename: rename(), self.emit, self.sent.append)
        self.begin()
        data = png_bytes()
        self.transfer.handle(data)
        self.transfer.handle(message(op="finish", id="c" * 32, sha256=hashlib.sha256(data).hexdigest()))
        self.assertFalse(self.transfer.active)
        self.assert_no_active_stages()

        self.transfer = Transfer(self.store, lambda rename: rename(), self.emit, self.sent.append)
        self.transfer.handle('{"op":"text","op":"text","id":"' + "d" * 32 + '","text":"x"}')
        self.assertEqual(self.sent[-1]["op"], "error")

    def test_integrity_mismatch_cleans_partial_and_never_publishes(self):
        self.begin()
        self.transfer.handle(png_bytes())
        self.transfer.handle(message(op="finish", id="b" * 32, sha256="0" * 64))
        self.assertFalse(self.transfer.active)
        self.assert_no_active_stages()
        self.assertFalse(any(event == "item" for event, _ in self.events))
        self.assertEqual(self.sent[-1]["op"], "error")

    def test_cancel_and_close_remove_partial_data(self):
        self.begin()
        self.transfer.handle(png_bytes()[:12])
        self.assertTrue(any(stage.active for stage in self.store.stages))
        self.transfer.handle(message(op="cancel", id="a" * 32))
        self.assertFalse(self.transfer.active)
        self.assert_no_active_stages()
        self.assertEqual(self.sent[-1], {"op": "cancel", "id": "a" * 32})
        self.assertFalse(any(event == "item" for event, _ in self.events))
        self.assertFalse(any(item.get("op") == "saved" for item in self.sent))

        sent_before_close = len(self.sent)
        self.transfer = Transfer(self.store, lambda rename: rename(), self.emit, self.sent.append)
        self.begin(batch_id="c" * 32)
        self.transfer.handle(png_bytes()[:12])
        self.transfer.close()
        self.assert_no_active_stages()
        self.assertFalse(self.transfer.active)
        self.assertFalse(any(event == "item" for event, _ in self.events))
        self.assertFalse(any(item.get("op") == "saved" for item in self.sent[sent_before_close:]))

    def test_progress_is_bounded_and_emitted_at_256kib_threshold(self):
        size = 300 * 1024
        # A TXT file lets this exercise chunk/progress behavior without
        # allocating a large media fixture or relying on image decoders.
        file_id = "b" * 32
        payload = b"a" * size
        self.begin([{"id": file_id, "name": "large.txt", "size": size}])
        for offset in range(0, size, 16 * 1024):
            self.transfer.handle(payload[offset:offset + 16 * 1024])
        progress = [item for item in self.sent if item.get("op") == "progress"]
        self.assertEqual(len(progress), 1)
        self.assertGreaterEqual(progress[0]["offset"], 256 * 1024)
        self.transfer.handle(message(op="finish", id=file_id, sha256=hashlib.sha256(payload).hexdigest()))
        self.assertFalse(self.transfer.active)
        self.assertEqual(self.sent[-1]["op"], "done")


if __name__ == "__main__":
    unittest.main()
