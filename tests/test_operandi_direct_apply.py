"""Verified first-send transactions over a small generated Layout model."""
from pathlib import Path
import re
import struct
import tempfile
import unittest

from test_live_mesh import _prop
import operandi_direct_apply as direct
import operandi_apply as apply


OLD, NEW, CAMERA = 0x10000000, 0x10000001, 0x30000000
# A28 independent native world export and actual Layout import exercise.
PLACEMENT = (2.125, 1.25, 3.375, -0.438499548695476, -0.077085349371526,
             0.27651307369075245, 0.8, 1.2, 1.4999999999999998)
LOCAL_POINTS = ((0., 0., 0.), (1., 0., 0.), (0., .25, 0.), (0., 0., -.5))
WORLD_POINTS = ((2.125, 1.25, 3.375), (2.8289384841918945, 1.4677536487579346, 3.6865346431732178),
                (2.06028413772583, 1.5377469062805176, 3.320104028610004),
                (2.442490577697754, 1.192243218421936, 2.697974177718405))


def motion(position=(0., 0., 0.), pivot=(0., 0., 0.), rotation=(0., 0., 0.), scale=(1., 1., 1.)):
    rows = [b"ObjectMotion\nNumChannels 9\n"]
    for i, value in enumerate(position + rotation + scale):
        rows.append(b"Channel %d\n{ Envelope\n  1\n  Key %.17g 0 0 0 0 0 0 0 0\n}\n" % (i, value))
    rows.extend((b"RotationOrder 3\nPivotPosition %.17g %.17g %.17g\nPivotRotation 0 0 0\n" % pivot,
                 b"Plugin PrimitiveHandler 1 MeshPrimitive\nEndPlugin\n\n"))
    return b"".join(rows)


class FakeLayout:
    LWI_OBJECT, LWI_LIGHT, LWI_CAMERA, LWI_BONE = 1, 2, 3, 4
    LWIP_POSITION, LWIP_W_POSITION, LWIP_ROTATION_ITEM, LWIP_SCALING, LWIP_PIVOT = range(5)
    framesPerSecond, frameStart, frameEnd = 24, 0, 60

    LWMESHITER_POINT = 1

    class ObjectInfo:
        def __init__(self, layout):
            self.layout = layout

        def filename(self, item):
            return self.layout.paths[item]

        def layerLoaded(self, item):
            return 0

        def meshInfo(self, item, evaluated):
            return self.layout

    def __init__(self, path=None, scene=""):
        self.paths = {OLD: str(path)} if path else {}
        self.live = {OLD: _prop(color=b"Artist's unsaved shader")} if path else {}
        self.filename = scene
        self.content_dir = str(Path(path).parent) if path else str(Path.cwd())
        self.selected = CAMERA
        self.current = OLD if path else None
        self.curTime = 17 / 24.0
        self.grid = "0.2"
        self.grid_calls = []
        self.fail_grid_once = False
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
        self.placement = None
        self.serialized_rotation_override = None
        self.live_rotation_override = None
        self.world_points = WORLD_POINTS

    def createMeshIterator(self, kind):
        return iter(range(1, len(LOCAL_POINTS) + 1))

    def iterateMesh(self, iterator):
        return next(iterator, None)

    def destroyMeshIterator(self, iterator):
        pass

    def pntBasePos(self, identity):
        return LOCAL_POINTS[identity - 1]

    def pntOtherPos(self, identity):
        return self.world_points[identity - 1]

    def LWDirInfoFunc(self, key):
        if key != "Content":
            raise AssertionError(key)
        return self.content_dir

    def LWInterfaceInfo(self):
        return self

    def LWItemInfo(self):
        return self

    def LWSceneInfo(self):
        return self

    def LWObjectInfo(self):
        return self.ObjectInfo(self)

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
        if item == NEW and self.placement is not None:
            if parameter == self.LWIP_SCALING:
                return self.placement[6:]
            if parameter == self.LWIP_ROTATION_ITEM:
                return self.live_rotation_override or self.placement[3:6]
            if parameter in (self.LWIP_POSITION, self.LWIP_W_POSITION):
                return self.live_position_override or self.placement[:3]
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
            if item == NEW and self.placement is not None:
                position = self.serialized_position_override or self.placement[:3]
                rotation = self.serialized_rotation_override or self.placement[3:6]
                rows.append(motion(position, saved_pivot, rotation, self.placement[6:]))
            else:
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
            self.grid_calls.append(argument)
            if self.fail_grid_once:
                self.fail_grid_once = False
                return 0
        elif action != "RefreshNow":
            raise AssertionError(line)
        return 1


class NativeDefaultLayout(FakeLayout):
    """Generated Layout 2025.0.5 ClearScene snapshot and native auto-framing."""
    frameEnd = 120
    fixture = Path(__file__).with_name("fixtures") / "native-default-layout-2025.0.5.lws"
    light1, light2 = 0x20000000, 0x20000001

    def __init__(self, folder, scene="(unnamed)", autoframe=True):
        super().__init__(scene=scene)
        self.default = self.fixture.read_bytes()
        self.content_dir = str(folder)
        self.grid = "1"
        self.curTime = 0.
        self.selected = None
        self.camera_position = (0., 0., -5.)
        self.camera_rotation = (0., 0., 0.)
        self.autoframe = autoframe
        self.damage_rotation = False
        self.damage_finalize = False
        self.finalize_calls = []
        self.materialize_content = False

    def first(self, kind, parent):
        return self.light1 if kind == self.LWI_LIGHT else super().first(kind, parent)

    def next(self, item):
        if item == self.light1:
            return self.light2
        return super().next(item)

    def param(self, item, parameter, time):
        values = direct._DEFAULT_POSES.get("%08x" % item)
        if values is None:
            return super().param(item, parameter, time)
        if item == CAMERA:
            values = (self.camera_position, self.camera_rotation, values[2], values[3])
            if parameter == self.LWIP_POSITION:
                return values[0]
        types = (self.LWIP_W_POSITION, self.LWIP_ROTATION_ITEM, self.LWIP_SCALING, self.LWIP_PIVOT)
        return values[types.index(parameter)]

    def snapshot(self):
        lines = self.default.splitlines(True)
        for (index, _), value in zip(direct._camera_position_keys(self.default), self.camera_position):
            lines[index] = re.sub(br"(^\s*Key\s+)[^\s]+", lambda match: match.group(1) + b"%.17g" % value,
                                  lines[index], count=1)
        if self.paths:
            start = next(index for index, line in enumerate(lines) if line.startswith(b"AddLight "))
            path = self.paths[NEW].encode()
            lines[start:start] = (b"LoadObjectLayer 1 10000001 " + path + b"\n" + motion()).splitlines(True)
            current = next(index for index, line in enumerate(lines) if line.startswith(b"CurrentLight "))
            lines.insert(current, b"CurrentObject 0\n")
            if self.materialize_content:
                lines.append(b"ContentDir :" + self.content_dir[1:].encode() + b"\n")
        return b"".join(lines)

    def command(self, line):
        if line.startswith("PositionByItemID "):
            _, camera, x, y, z = line.split()
            self.finalize_calls.append((camera, (float(x), float(y), float(z))))
            if self.damage_finalize:
                self.camera_rotation = (.1, 0., 0.)
            return 1
        result = super().command(line)
        if line.startswith("LoadObject ") and self.autoframe:
            self.camera_position = (.5, .5, -3.559999942779541)
            if self.damage_rotation:
                self.camera_rotation = (.1, 0., 0.)
        return result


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

    def test_grid_restore_attempts_original_even_if_temporary_change_fails(self):
        self.lw.fail_grid_once = True
        with self.assertRaisesRegex(ValueError, "GridSize"):
            direct.restore_grid(self.lw, "0.2")
        self.assertEqual(list(map(float, self.lw.grid_calls)), [0.4, 0.2])
        self.assertEqual(self.lw.grid, "0.2")

    def test_grid_restore_chooses_finite_distinct_fallback(self):
        original = "1e308"
        direct.restore_grid(self.lw, original)
        self.assertEqual(list(map(float, self.lw.grid_calls)), [5e307, 1e308])
        self.assertEqual(self.lw.grid, original)

    def test_untitled_scene_keeps_unsaved_existing_object_and_camera(self):
        original = direct.normalize_snapshot(self.lw, self.lw.snapshot())
        shader = self.lw.live[OLD]
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.authorized, 1)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.current, OLD)
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual(list(map(float, self.lw.grid_calls)), [0.4, 0.2])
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

    def test_untouched_native_default_accepts_only_verified_camera_framing(self):
        self.lw = NativeDefaultLayout(self.root)
        self.lw.default = self.lw.default.replace(b"FramesPerSecond 24", b"FramesPerSecond 30").replace(
            b"NavigationDesiredDevice Mouse", b"NavigationDesiredDevice Keyboard")
        self.lw.framesPerSecond = 30
        self.lw.materialize_content = True
        original = self.lw.default
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.lw.selected, NEW)
        self.assertEqual(self.lw.loads, 1)
        self.assertEqual(self.lw.finalize_calls, [("30000000", self.lw.camera_position)])
        verified = (self.root / "verified.lws").read_bytes()
        self.assertNotEqual([value for _, value in direct._camera_position_keys(original)],
                            [value for _, value in direct._camera_position_keys(verified)])
        self.assertEqual((self.root / "before.lws").read_bytes(), self.lw.default)
        self.assertIn(b"ContentDir :" + str(self.root)[1:].encode(), verified)
        compare = direct._compare_framed_camera(original, verified, self.lw.camera_position)
        self.assertEqual(direct.check_addition(original, compare, str(self.stage), str(self.root)), target)

    def test_fresh_identity_preserves_unverified_content_directory_row_exactly(self):
        for getter_unavailable in (False, True):
            with self.subTest(getter_unavailable=getter_unavailable), tempfile.TemporaryDirectory() as folder:
                stage = Path(folder) / "model.lwo"
                stage.write_bytes(self.stage.read_bytes())
                lw = NativeDefaultLayout(folder)
                row = b"ContentDir Relative Content Directory\n"
                lw.default += row
                if getter_unavailable:
                    lw.LWDirInfoFunc = None
                change = direct.Addition(lw, folder, lambda: True)
                target, _, _ = change.apply(stage.read_bytes(), self.approve)
                self.assertEqual(target, "10000001")
                self.assertIn(row, (Path(folder) / "before.lws").read_bytes())
                self.assertIn(row, (Path(folder) / "verified.lws").read_bytes())
                self.assertEqual(lw.loads, 1)

    def test_fresh_identity_never_normalizes_an_unverified_added_content_row(self):
        self.lw = NativeDefaultLayout(self.root)
        self.lw.LWDirInfoFunc = None
        self.lw.materialize_content = True
        with self.assertRaisesRegex(apply.RestoreError, "changed existing scene data"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(self.lw.loads, 1)
        self.assertFalse((self.root / "verified.lws").exists())
        self.assertTrue((self.root / "before.lws").exists())

    def test_fresh_identity_known_content_mismatch_refuses_before_load(self):
        self.lw = NativeDefaultLayout(self.root)
        other = self.root / "other"
        other.mkdir()
        self.lw.default += b"ContentDir " + str(other).encode() + b"\n"
        with self.assertRaisesRegex(ValueError, "Scene copy disagrees.*content directory"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(self.lw.loads, 0)
        self.assertEqual(self.authorized, 0)

    def test_authored_empty_untitled_camera_or_light_refuses_before_load(self):
        for authored in ("camera", "light"):
            with self.subTest(authored=authored), tempfile.TemporaryDirectory() as folder:
                stage = Path(folder) / "model.lwo"
                stage.write_bytes(self.stage.read_bytes())
                lw = NativeDefaultLayout(folder)
                if authored == "camera":
                    lw.camera_position = (.25, .5, -6.)
                else:
                    lw.default = lw.default.replace(b"Key -2 0 0 0 0 0 0 0 0", b"Key -3 0 0 0 0 0 0 0 0", 1)
                change = direct.Addition(lw, folder, lambda: True)
                with self.assertRaisesRegex(ValueError, "Save and reopen.*camera"):
                    change.apply(stage.read_bytes(), self.approve)
                self.assertEqual(lw.loads, 0)
                self.assertFalse(change.changed)
        self.assertEqual(self.authorized, 0)

    def test_named_default_scene_never_accepts_camera_framing(self):
        for autoframe in (False, True):
            with self.subTest(autoframe=autoframe), tempfile.TemporaryDirectory() as folder:
                stage = Path(folder) / "model.lwo"
                stage.write_bytes(self.stage.read_bytes())
                lw = NativeDefaultLayout(folder, scene=str(Path(folder) / "Named.lws"), autoframe=autoframe)
                change = direct.Addition(lw, folder, lambda: True)
                if autoframe:
                    with self.assertRaisesRegex(apply.RestoreError, "pose changed"):
                        change.apply(stage.read_bytes(), self.approve)
                    self.assertFalse((Path(folder) / "verified.lws").exists())
                else:
                    self.assertEqual(change.apply(stage.read_bytes(), self.approve)[0], "10000001")
                self.assertEqual(lw.finalize_calls, [])

    def test_fresh_camera_exception_refuses_other_pose_changes(self):
        self.lw = NativeDefaultLayout(self.root)
        self.lw.damage_rotation = True
        with self.assertRaisesRegex(apply.RestoreError, "more than its default camera framing"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertFalse((self.root / "verified.lws").exists())

    def test_fresh_camera_finalization_when_native_position_stays_at_default(self):
        self.lw = NativeDefaultLayout(self.root, autoframe=False)
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.lw.finalize_calls, [("30000000", (0., 0., -5.))])
        self.assertEqual(self.lw.selected, NEW)

    def test_fresh_camera_finalization_refuses_any_pose_change(self):
        self.lw = NativeDefaultLayout(self.root)
        self.lw.damage_finalize = True
        with self.assertRaisesRegex(apply.RestoreError, "pose or selection during camera finalization"):
            self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(len(self.lw.finalize_calls), 1)
        self.assertFalse((self.root / "verified.lws").exists())
        self.assertTrue((self.root / "before.lws").exists())

    def test_fresh_scene_with_camera_only(self):
        self.lw = FakeLayout(scene=str(self.root / "Starter.lws"))
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.assertEqual(target, "10000001")
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.history, ["Camera position"])

    def test_fresh_default_scene_keeps_first_prop_current(self):
        self.lw = FakeLayout(scene=str(self.root / "Starter.lws"))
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

    def imported(self, change, lw, stage):
        change.changed = True
        lw.command("LoadObject " + str(stage))
        lw.placement = PLACEMENT

    def test_explicit_transform_uses_verified_import_and_world_geometry(self):
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        change = self.addition()
        target, _, _ = change.apply(data, self.approve, PLACEMENT,
                                    lambda: self.imported(change, self.lw, self.stage))
        self.assertEqual(target, "10000001")
        self.assertEqual(self.authorized, 1)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual(self.lw.history, ["Camera position"])
        # Confirmation validates the archived initial placement and permits
        # later animation or other authored placement changes on the prop.
        self.lw.serialized_rotation_override = (0.3, 0.2, 0.1)
        self.lw.live_rotation_override = (0.3, 0.2, 0.1)
        self.assertEqual(direct.verify_current(self.lw, str(self.root), target, lambda: True, PLACEMENT)[0], target)
        verified = self.root / "verified.lws"
        original = verified.read_bytes()
        verified.write_bytes(original.replace(b"RotationOrder 3", b"RotationOrder 2"))
        with self.assertRaisesRegex(ValueError, "rotation order"):
            direct.verify_current(self.lw, str(self.root), target, lambda: True, PLACEMENT)
        self.assertEqual(self.lw.loads, 1)

    def test_transformed_first_prop_accepts_only_equivalent_new_content_row(self):
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        self.lw = FakeLayout(scene=str(self.root / "Starter.lws"))
        self.lw.selected = None
        self.lw.content_dir = str(self.root)
        content = str(self.root)
        record = b"ContentDir " + (content if self.root.drive else ":" + content[1:]).encode() + b"\n"
        change = self.addition()
        def import_scene():
            self.imported(change, self.lw, self.stage)
            self.lw.extra_scene = record
        target, _, _ = change.apply(data, self.approve, PLACEMENT, import_scene)
        self.assertEqual(target, "10000001")
        self.assertNotIn(b"ContentDir", (self.root / "before.lws").read_bytes())
        self.assertIn(record, (self.root / "verified.lws").read_bytes())
        self.assertEqual(direct.verify_current(self.lw, str(self.root), target, lambda: True, PLACEMENT)[0], target)

    def test_transformed_content_change_or_ambiguous_row_refuses_after_import(self):
        data = _prop(points=LOCAL_POINTS)
        other = self.root / "other"
        other.mkdir()
        matching = b"ContentDir " + str(self.root).encode() + b"\n"
        different = b"ContentDir " + str(other).encode() + b"\n"
        for populated, row, content in ((False, different, self.root),
                                        (False, matching * 2, self.root),
                                        (False, matching, other),
                                        (True, matching, self.root)):
            with self.subTest(populated=populated, row=row, content=content), tempfile.TemporaryDirectory() as folder:
                stage = Path(folder) / "model.lwo"
                stage.write_bytes(data)
                lw = FakeLayout(self.before if populated else None, scene=str(self.root / "Starter.lws"))
                lw.content_dir = str(self.root)
                change = direct.Addition(lw, folder, lambda: True)
                def import_scene():
                    self.imported(change, lw, stage)
                    lw.extra_scene = row
                    lw.content_dir = str(content)
                with self.assertRaisesRegex(apply.RestoreError, "content directory|changed existing scene data"):
                    change.apply(data, self.approve, PLACEMENT, import_scene)
                self.assertEqual(lw.loads, 1)
                self.assertTrue((Path(folder) / "before.lws").exists())
                self.assertFalse((Path(folder) / "verified.lws").exists())

    def test_transformed_content_getter_is_required_before_mutation(self):
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        self.lw.LWDirInfoFunc = None
        with self.assertRaisesRegex(ValueError, "content directory"):
            self.addition().apply(data, self.approve, PLACEMENT, lambda: self.fail("No import allowed"))
        self.assertEqual(self.authorized, 0)
        self.assertEqual(self.lw.loads, 0)
        # The ordinary LoadObject route does not depend on the directory getter.
        self.addition().apply(data, self.approve)
        self.assertEqual(self.lw.loads, 1)

    def test_transformed_initial_duplicate_content_refuses_before_load(self):
        self.lw.extra_scene = (b"ContentDir " + str(self.root).encode() + b"\n") * 2
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "content directory"):
            self.addition().apply(data, self.approve, PLACEMENT, lambda: self.fail("No import allowed"))
        self.assertEqual(self.authorized, 0)
        self.assertEqual(self.lw.loads, 0)

    def test_transformed_preserves_existing_content_row(self):
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        content = str(self.root)
        record = b"ContentDir " + (content if self.root.drive else ":" + content[1:]).encode() + b"\n"
        self.lw.extra_scene = record
        change = self.addition()
        change.apply(data, self.approve, PLACEMENT, lambda: self.imported(change, self.lw, self.stage))
        self.assertIn(record, (self.root / "before.lws").read_bytes())
        self.assertIn(record, (self.root / "verified.lws").read_bytes())

    def test_transformed_content_change_during_authorization_refuses_before_load(self):
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        other = self.root / "other"
        other.mkdir()
        def change_content():
            self.lw.content_dir = str(other)
        with self.assertRaisesRegex(ValueError, "content directory changed before addition"):
            self.addition().apply(data, change_content, PLACEMENT, lambda: self.fail("No import allowed"))
        self.assertEqual(self.lw.loads, 0)

    def test_explicit_placement_refuses_wrong_live_and_serialized_values(self):
        changes = {"serialized_rotation_override": (0.3, 0.2, 0.1),
                   "live_rotation_override": (0.3, 0.2, 0.1),
                   "world_points": ((0., 0., 0.),) + WORLD_POINTS[1:]}
        for attribute, value in changes.items():
            with self.subTest(attribute=attribute), tempfile.TemporaryDirectory() as folder:
                stage = Path(folder) / "model.lwo"
                data = _prop(points=LOCAL_POINTS)
                stage.write_bytes(data)
                lw = FakeLayout(self.before)
                setattr(lw, attribute, value)
                change = direct.Addition(lw, folder, lambda: True)
                with self.assertRaisesRegex(apply.RestoreError, "transform|placement|world geometry"):
                    change.apply(data, self.approve, PLACEMENT, lambda: self.imported(change, lw, stage))
                self.assertFalse((Path(folder) / "verified.lws").exists())
                self.assertTrue((Path(folder) / "before.lws").exists())
                self.assertEqual(lw.loads, 1)

    def test_explicit_placement_checks_local_pivot_and_callback_before_load(self):
        data = _prop(points=LOCAL_POINTS, pivot=(1., 0., 0.))
        self.stage.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "local layer"):
            self.addition().apply(data, self.approve, PLACEMENT, lambda: self.fail("Preflight must refuse before import"))
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "scene import"):
            self.addition().apply(data, self.approve, PLACEMENT)
        for placement in (PLACEMENT[:-1], PLACEMENT[:-1] + (0.,), PLACEMENT[:-1] + (float("nan"),)):
            with self.assertRaisesRegex(ValueError, "Layout placement"):
                self.addition().apply(data, self.approve, placement, lambda: self.fail("Preflight must refuse before import"))
        self.assertEqual(self.authorized, 0)
        self.assertEqual(self.lw.loads, 0)

    def test_tampered_import_refuses_without_marking_scene_changed(self):
        data = _prop(points=LOCAL_POINTS)
        self.stage.write_bytes(data)
        change = self.addition()
        def refuse():
            raise ValueError("Source scene changed")
        with self.assertRaisesRegex(ValueError, "Source scene changed"):
            change.apply(data, self.approve, PLACEMENT, refuse)
        self.assertFalse(change.changed)
        self.assertEqual(self.lw.loads, 0)

    def test_motion_requires_static_key_time_and_one_key_per_channel(self):
        rows = motion(PLACEMENT[:3], rotation=PLACEMENT[3:6], scale=PLACEMENT[6:])
        for invalid in (rows.replace(b"RotationOrder 3", b"RotationOrder 2"),
                        rows.replace(b"  1\n", b"  2\n", 1),
                        rows.replace(b"  Key 2.125 0", b"  Key 2.125 1", 1)):
            with self.assertRaisesRegex(ValueError, "transform|rotation order|envelope"):
                direct._motion_identity(invalid, (0., 0., 0.), PLACEMENT)

    def test_changed_live_prop_prevents_delayed_confirmation(self):
        target, _, _ = self.addition().apply(self.stage.read_bytes(), self.approve)
        self.lw.live[NEW] = _prop(color=b"Corrupted")
        with self.assertRaisesRegex(ValueError, "surface graph"):
            direct.verify_current(self.lw, str(self.root), target, lambda: True)
        self.assertEqual(self.lw.selected, CAMERA)
        self.assertEqual(self.lw.loads, 1)


if __name__ == "__main__":
    unittest.main()
