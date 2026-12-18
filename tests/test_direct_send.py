"""First-send regression checks using generated LWSC 8 snapshot pairs."""
from pathlib import Path
import tempfile
import unittest

from live_preservation import check_prop_addition, PreservationError


class DirectSendTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.before = root / "before.lws"
        self.after = root / "after.lws"
        self.model = root / "New Prop.lwo"
        self.model.touch()
        self.first = (b"LWSC\n8\nCurrentFrame 17\nLoadObjectLayer 1 10000000 Box.lwo\n"
                      b"ObjectMotion\n{ Envelope\n  Key 1 0 0 0 0 0 0 0 0\n}\n")
        self.end = b"AddCamera 30000000\nGridSize 0.2\nCurrentObject 0\nCurrentCamera 0\n"
        self.prop = (b"LoadObjectLayer 1 10000001 New Prop.lwo\nObjectMotion\n"
                     b"Plugin PrimitiveHandler 1 MeshPrimitive\nEndPlugin\n\n")
        self.before.write_bytes(self.first + self.end)
        self.result = self.first + self.prop + self.end

    def check(self, data):
        self.after.write_bytes(data)
        return check_prop_addition(self.before, self.after, self.model)

    def test_identifies_new_prop_without_its_selection(self):
        self.assertEqual(self.check(self.result), "10000001")

    def test_detects_grid_selection_frame_and_key_changes(self):
        for old, new in [(b"GridSize 0.2", b"GridSize 1"), (b"CurrentObject 0", b"CurrentObject 1"),
                         (b"CurrentFrame 17", b"CurrentFrame 0"), (b"Key 1", b"Key 2")]:
            with self.subTest(old=old), self.assertRaises(PreservationError):
                self.check(self.result.replace(old, new))

    def test_rejects_duplicate_missing_wrong_layer_or_wrong_model(self):
        for data in (self.result + self.prop.replace(b"10000001", b"10000002"),
                     self.result.replace(b"10000001", b"10000000"),
                     self.result.replace(b"Layer 1 10000001", b"Layer 2 10000001"),
                     self.result.replace(b"New Prop.lwo", b"Different.lwo"),
                     self.prop.join([b"LWSC\n8\n", self.end])):
            with self.subTest(data=data), self.assertRaises(PreservationError):
                self.check(data)
