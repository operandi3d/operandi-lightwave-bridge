"""Offline tests of the live-shot preservation check, using generated text."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from live_preservation import PreservationError, compare_snapshots


MESH_AND_BONES = """LoadObjectLayer 2 10000000 Objects/Original prop.lwo
ObjectMotion
NumChannels 9
Channel 0
{ Envelope
  2
  Key 0.0 0 0 0 0 0 0 1.0 0
  Key 1.0 1 0 0 0 0 1.0 0 0
  Behaviors 1 1
}
ParentItem 10000001
AddBone 40000000
BoneName Root
ParentItem 10000000
AddBone 40010000
BoneName Tip
ParentItem 40000000
"""

SHOT = """LWSC
8
CurrentFrame 12
FramesPerSecond 24
""" + MESH_AND_BONES + """AddNullObject 10000001 Goal
ObjectMotion
NumChannels 9
Channel 0
{ Envelope
  5
  Key 0.15 0 0 0 0 0 0 0.44975013881177117181 0
  Key 0.60 0.5 0 0 0 0 0.36 0.09 0
  Key 0.60 0.625 0 0 0 0 -0.11 -0.34 0
  Key 0.15 1 0 0 0 0 -0.27 -0.18 0
  Key 0.15 1.25 0 0 0 0 0 0 0
  Behaviors 1 1
}
LoadObjectLayer 1 10000002 Background.lwo
AddLight 20000000
LightName Fill
AddCamera 30000000
CameraName Fixture Camera
ZoomFactor 1.944444
Plugin ViewportObjectHandler 1 .VPR
LoadObjectLayer 1 10000000 plugin-private.lwo
EndPlugin
CurrentObject 2
"""


class LivePreservationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.before = self.folder / "Before.lws"
        self.after = self.folder / "After.lws"
        self.before.write_text(SHOT, encoding="utf-8")
        self.target = self.folder / "Objects/Revised prop.lwo"
        self.update = {"item_id": "10000000", "new_path": self.target}
        self.revised = SHOT.replace("Objects/Original prop.lwo", "Objects/Revised prop.lwo")

    def compare(self, text, **args):
        self.after.write_bytes(text.encode("utf-8"))
        compare_snapshots(self.before, self.after, **args)

    def test_exact_and_changed_path(self):
        self.compare(SHOT)
        for serialized in (
            "Objects/Revised prop.lwo", str(self.target),
            (":" + str(self.target).lstrip("/") if os.name != "nt" else self.target.as_posix()),
            '"Objects/Revised prop.lwo"',
        ):
            with self.subTest(serialized=serialized):
                revised = SHOT.replace("Objects/Original prop.lwo", serialized)
                self.compare(revised, **self.update)

    def test_accepts_small_decimal_format_changes(self):
        equivalent = self.revised.replace("0.44975013881177117181", "0.44975013881177122732")
        equivalent = equivalent.replace("ZoomFactor 1.944444", "ZoomFactor 1.944444000001")
        self.compare(equivalent.replace("\n", "\r\n"), **self.update)

    def test_rejects_wrong_or_unchanged_destination(self):
        with self.assertRaisesRegex(PreservationError, "wrong object path"):
            self.compare(self.revised.replace("Revised prop.lwo", "Other/Revised prop.lwo"), **self.update)
        with self.assertRaisesRegex(PreservationError, "path did not change"):
            self.compare(SHOT, **self.update)
        with self.assertRaisesRegex(PreservationError, "missing object layer target"):
            self.compare(SHOT, item_id="10000001", new_path=self.target)

    def test_phase_zero_layer_replacement_lost_mesh_and_bones(self):
        with self.assertRaisesRegex(PreservationError, r"10000000 .*40000000 .*40010000"):
            self.compare(SHOT.replace(MESH_AND_BONES, ""), **self.update)

    def test_phase_zero_scripted_undo_lost_key(self):
        undo = SHOT.replace("  5\n", "  4\n").replace("  Key 0.60 0.5 0 0 0 0 0.36 0.09 0\n", "")
        with self.assertRaisesRegex(PreservationError, "key count changed from 7 to 6"):
            self.compare(undo)

    def test_rejects_other_shot_edits(self):
        changes = (
            ("LoadObjectLayer 2 10000000", "LoadObjectLayer 1 10000000", "layer changed"),
            ("AddLight 20000000", "AddLight 20000001", "item IDs changed"),
            ("Background.lwo", "Edited Background.lwo", "scene changed"),
            ("ParentItem 10000001", "ParentItem 10000002", "scene changed"),
            ("Key 1.0 1", "Key 1.000000000002 1", "scene changed"),
            ("ZoomFactor 1.944444", "ZoomFactor 1.95", "scene changed"),
            ("CurrentFrame 12", "CurrentFrame 0", "scene changed"),
            ("CurrentObject 2", "CurrentObject 0", "scene changed"),
            ("plugin-private.lwo", "altered.lwo", "scene changed"),
        )
        for old, new, error in changes:
            with self.subTest(old=old), self.assertRaisesRegex(PreservationError, error):
                self.compare(self.revised.replace(old, new), **self.update)

    def test_rejects_malformed_snapshot(self):
        with self.assertRaisesRegex(PreservationError, "duplicate Layout item ID"):
            self.compare(SHOT + "AddNullObject 10000001 Duplicate\n")
        with self.assertRaisesRegex(PreservationError, "unclosed block"):
            self.compare(SHOT.replace("EndPlugin", ""))
