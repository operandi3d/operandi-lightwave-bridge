"""Verified first-send transactions over a small generated Layout model."""
from pathlib import Path
import struct
import tempfile
import unittest

from test_live_mesh import _prop
import operandi_direct_apply as direct
import operandi_apply as apply


OLD, NEW, CAMERA = 0x10000000, 0x10000001, 0x30000000


def motion(position=(0., 0., 0.), pivot=(0., 0., 0.)):
    rows = [b"ObjectMotion\nNumChannels 9\n"]
    for i, value in enumerate(position + (0., 0., 0., 1., 1., 1.)):
        rows.append(b"Channel %d\n{ Envelope\n  1\n  Key %.17g 0 0 0 0 0 0 0 0\n}\n" % (i, value))
    rows.extend((b"RotationOrder 3\nPivotPosition %.17g %.17g %.17g\nPivotRotation 0 0 0\n" % pivot,
                 b"Plugin PrimitiveHandler 1 MeshPrimitive\nEndPlugin\n\n"))
    return b"".join(rows)


class FakeLayout:
    LWI_OBJECT, LWI_LIGHT, LWI_CAMERA, LWI_BONE = 1, 2, 3, 4
    LWIP_POSITION, LWIP_W_POSITION, LWIP_ROTATION_ITEM, LWIP_SCALING, LWIP_PIVOT = range(5)
    framesPerSecond, frameStart, frameEnd = 24, 0, 60

    class ObjectInfo:
        def __init__(self, paths):
            self.paths = paths

        def filename(self, item):
            return self.paths[item]

    def __init__(self, path=None, scene=""):
        self.paths = {OLD: str(path)} if path else {}
        self.live = {OLD: _prop(color=b"Artist's unsaved shader")} if path else {}
        self.filename = scene
        self.selected = CAMERA
        self.current = OLD if path else None
        self.curTime = 17 / 24.0
        self.grid = "0.2"
        self.camera = b"8"
        self.history = ["Camera position"]
        self.load_fails = False
        self.backup_fails = False
        self.damage_camera = False
        self.damage_old_mesh = False
        self.fail_import_mesh = False
        self.loads = 0
        self.extra_scene = b""
        self.live_position_override = None
        self.serialized_position_override = None
        self.serialized_pivot_override = None

    def LWInterfaceInfo(self):
        return self

    def LWItemInfo(self):
        return self

    def LWSceneInfo(self):
        return self

    def LWObjectInfo(self):
        return self.ObjectInfo(self.paths)

    def selected_items(self):
        return [self.selected] if self.selected is not None else []

    def first(self, kind, parent):
        if kind == self.LWI_CAMERA:
            return CAMERA
        if kind == self.LWI_OBJECT:
            return min(self.paths) if self.paths else None
        return None

    def next(self, obj):
        return min((item for item in self.paths if item > obj), default=None)

    def param(self, item, parameter, time):
        if item == CAMERA:
            return (float(self.camera), 0., 0.)
        if parameter == self.LWIP_SCALING:
            return (1., 1., 1.)
        if parameter in (self.LWIP_POSITION, self.LWIP_W_POSITION, self.LWIP_PIVOT):
            if item == NEW and parameter != self.LWIP_PIVOT and self.live_position_override is not None:
                return self.live_position_override
            return self.pivot(item)
        return (0., 0., 0.)

    def pivot(self, item):
        return direct.mesh._load(self.live[item], "Fixture").layer[1]

    def snapshot(self):
        rows = [b"LWSC\n8\nCurrentFrame 17\n"]
        for item, name in sorted(self.paths.items()):
            rows.append(b"LoadObjectLayer 1 %08x %s\n" % (item, name.encode()))
            pivot = self.pivot(item)
            position = self.serialized_position_override if item == NEW and self.serialized_position_override is not None else pivot
            saved_pivot = self.serialized_pivot_override if item == NEW and self.serialized_pivot_override is not None else pivot
            rows.append(motion(position, saved_pivot))
        rows.extend((b"AddCamera 30000000\nCameraMotion\n{ Envelope\n  Key " + self.camera + b" 0 0 0 0 0 0 0 0\n}\n",
                     b"CurrentObject %d\n" % sorted(self.paths).index(self.current) if self.current else b"",
                     b"CurrentCamera 0\nGridSize " + self.grid.encode() + b"\n"))
        return b"".join(rows) + self.extra_scene

    def command(self, line):
        action, _, argument = line.partition(" ")
        if action == "SaveSceneCopy":
            Path(argument).write_bytes(self.snapshot())
        elif action == "SaveObjectCopy":
            if self.backup_fails:
                return 0
            Path(argument).write_bytes(self.live[self.selected])
        elif action == "SelectItem":
            self.selected = int(argument, 16)
            if self.selected in self.paths:
                self.current = self.selected
        elif action == "LoadObject":
            self.loads += 1
            self.paths[NEW] = argument
            self.live[NEW] = _prop(color=b"Changed") if self.fail_import_mesh else Path(argument).read_bytes()
            self.selected = NEW
            self.current = NEW
            self.grid = "1"
            if self.damage_camera:
                self.camera = b"1"
            if self.damage_old_mesh:
                self.live[OLD] = _prop(color=b"Changed")
            if self.load_fails:
                return 0
        elif action == "GridSize":
            self.grid = argument
        elif action != "RefreshNow":
            raise AssertionError(line)
        return 1


class DirectApplyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.before = self.root / "Old Prop.lwo"
        self.before.write_bytes(_prop())
        self.stage = self.root / "model.lwo"
        self.stage.write_bytes(_prop())
        self.lw = FakeLayout(self.before)
        self.authorized = 0
        self.valid = True

    def addition(self):
        return direct.Addition(self.lw, str(self.root), lambda: self.valid)

    def approve(self):
        self.authorized += 1

    def test_untitled_scene_keeps_unsaved_existing_object_and_camera(self):
        original = direct.normalize_snapshot(self.lw, self.lw.snapshot())
        shader = self.lw.live[OLD]
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.authorized, 1)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.current, OLD)
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual(self.lw.camera, b"8")
        self.assertEqual(self.lw.history, ["Camera position"])
        self.assertEqual(self.lw.live[OLD], shader)
        self.assertEqual(self.before.read_bytes(), _prop())
        self.assertEqual((self.root / "prior-10000000.lwo").read_bytes(), shader)
        self.assertIn(b"prior-10000000.lwo", (self.root / "before.lws").read_bytes())
        self.assertEqual(direct.check_addition(original, (self.root / "verified.lws").read_bytes(), str(self.stage)), target)
        verified = direct.verify_current(self.lw, str(self.root), target, lambda: True)
        self.assertEqual(verified[0], target)
        self.assertEqual(self.lw.loads, 1)
        self.assertEqual(self.lw.selected, CAMERA)

    def test_fresh_scene_with_camera_only(self):
        self.lw = FakeLayout()
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.history, ["Camera position"])

    def test_fresh_default_scene_keeps_first_prop_current(self):
        self.lw = FakeLayout()
        self.lw.selected = None
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.lw.selected, NEW)

    def test_populated_scene_without_selection_refuses_before_addition(self):
        self.lw.selected = None
        with self.assertRaisesRegex(ValueError, "empty selection"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(self.lw.loads, 0)
        self.assertEqual(self.authorized, 0)

    def test_dangerous_existing_scene_dependency_refuses_before_load(self):
        for plugin in (b"Plugin MasterHandler 1 Scene Master\nEndPlugin\n",
                       b"Plugin PrimitiveHandler 1 Instancer\nEndPlugin\n"):
            with self.subTest(plugin=plugin), tempfile.TemporaryDirectory() as root:
                model = Path(root) / "model.lwo"
                model.write_bytes(self.stage.read_bytes())
                lw = FakeLayout(self.before)
                lw.extra_scene = plugin
                change = direct.Addition(lw, root, lambda: True)
                with self.assertRaisesRegex(ValueError, "plug-ins|instancing"):
                    change.apply(model.read_bytes(), self.approve)
                self.assertEqual(lw.loads, 0)
                self.assertFalse((Path(root) / "before.lws").exists())

    def test_failed_prior_backup_prevents_any_load(self):
        self.lw.backup_fails = True
        with self.assertRaisesRegex(ValueError, "SaveObjectCopy"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.loads, 0)
        self.assertEqual(self.authorized, 0)

    def test_cancel_after_backup_prevents_loading(self):
        def refuse():
            raise ValueError("Cancelled")
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.addition().apply(self.stage.read_bytes(), refuse)
        self.assertEqual(self.lw.loads, 0)
        self.assertTrue((self.root / "before.lws").exists())

    def test_command_failure_after_possible_addition_preserves_recovery(self):
        self.lw.load_fails = True
        with self.assertRaisesRegex(apply.RestoreError, "Addition unconfirmed"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(self.lw.loads, 1)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertTrue((self.root / "before.lws").exists())
        self.assertFalse((self.root / "verified.lws").exists())

    def test_camera_or_prior_mesh_damage_stops_confirmation(self):
        for mutation in ("damage_camera", "damage_old_mesh", "fail_import_mesh"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as root:
                model = Path(root) / "model.lwo"
                model.write_bytes(self.stage.read_bytes())
                lw = FakeLayout(self.before)
                setattr(lw, mutation, True)
                change = direct.Addition(lw, root, lambda: True)
                with self.assertRaises(apply.RestoreError):
                    change.apply(model.read_bytes(), self.approve)
                self.assertTrue((Path(root) / "before.lws").exists())
                self.assertFalse((Path(root) / "verified.lws").exists())
                self.assertEqual(lw.loads, 1)

    def translated(self):
        pivot = (2., 1., 3.)
        points = ((2., 1., 3.), (3., 1., 3.), (3., 2., 3.), (2., 2., 3.))
        data = _prop(points=points, pivot=pivot)
        self.stage.write_bytes(data)
        return pivot, data

    def test_translated_prop_verifies_exact_layer_and_initial_placement(self):
        pivot, data = self.translated()
        target, _, _ = self.addition().apply(data, self.approve)
        self.assertEqual(target, "10000001")
        verified = (self.root / "verified.lws").read_bytes()
        direct._validate_placement(verified, target, pivot)
        direct.verify_import(data, self.lw.live[NEW])
        self.assertEqual(self.lw.selected, CAMERA)
        # Artist animation after the addition is welcome. A late receipt
        # verifies exact mesh data, not the original placement again.
        self.lw.live_position_override = (3., 1., 3.)
        self.lw.serialized_position_override = (3., 1., 3.)
        self.assertEqual(direct.verify_current(self.lw, str(self.root), target, lambda: True)[0], target)

    def test_serialized_translation_compares_the_stored_f32_coordinate(self):
        component, = struct.unpack(">f", struct.pack(">f", 1.2))
        pivot = (2.125, component, 3.375)
        rounded = (2.125, 1.2, 3.375)
        direct._motion_identity(motion(rounded, rounded), pivot)
        with self.assertRaisesRegex(ValueError, "transform"):
            direct._motion_identity(motion((2.126, component, 3.375), pivot), pivot)

    def test_wrong_translated_live_or_serialized_placement_stops_confirmation(self):
        for attr in ("live_position_override", "serialized_position_override", "serialized_pivot_override"):
            with self.subTest(attr=attr), tempfile.TemporaryDirectory() as root:
                _, data = self.translated()
                (Path(root) / "model.lwo").write_bytes(data)
                lw = FakeLayout(self.before)
                setattr(lw, attr, (9., 1., 3.))
                change = direct.Addition(lw, root, lambda: True)
                with self.assertRaisesRegex(apply.RestoreError, "placement|transform|pivot"):
                    change.apply(data, self.approve)
                self.assertFalse((Path(root) / "verified.lws").exists())
                self.assertTrue((Path(root) / "before.lws").exists())
                self.assertEqual(lw.loads, 1)

    def test_nonfinite_pivot_refuses_before_load(self):
        data = _prop(pivot=(float("inf"), 0., 0.))
        self.stage.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "Nonfinite"):
            self.addition().apply(data, self.approve)
        self.assertEqual(self.lw.loads, 0)

    def test_changed_live_prop_prevents_delayed_confirmation(self):
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.lw.live[NEW] = _prop(color=b"Corrupted")
        with self.assertRaisesRegex(ValueError, "surface graph"):
            direct.verify_current(self.lw, str(self.root), target, lambda: True)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.loads, 1)


if __name__ == "__main__":
    unittest.main()
