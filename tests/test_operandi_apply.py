"""Run the Layout apply transaction against generated in-memory scenes."""
import os
from pathlib import Path
import tempfile
import unittest

from test_live_mesh import _POINTS, _prop
import operandi_apply
import operandi_live_mesh as mesh
import operandi_wire as wire


_PROP = 0x10000000
_PARENT = 0x10000001
_CAMERA = 0x30000000
_TARGET = "%08x" % _PROP
_TICKET = "a" * 32


class FakeLayout:
    """Selection and the last selected object are separate Layout state."""

    LWI_OBJECT, LWI_LIGHT, LWI_CAMERA, LWI_BONE = range(1, 5)
    LWIP_W_POSITION, LWIP_ROTATION_ITEM, LWIP_SCALING, LWIP_PIVOT = range(4)
    framesPerSecond, frameStart, frameEnd = 24, 0, 60

    def __init__(self, shot, prop):
        self.filename = str(shot)
        self.paths = {_PROP: str(prop)}
        self.chosen = [_CAMERA]
        self.last_object = _PARENT
        self.curTime = 17 / 24.0
        self.camera_x = b"4.5"
        self.mesh = _prop(native=True, color=b"Blue", image=b"Unsaved.png", smooth=0.5)
        self.calls = []
        self.fail_once = None
        self.corrupt_mesh = False
        self.corrupt_scene = False
        self.corrupt_restore = False
        self.damage_scene_on_replace = False
        self.on_select = lambda item: None
        self.target_dependency = b""
        self.undo_history = ["Camera.Position X=4.5"]
        self.grid = "0.2"
        self.auto_grid = False
        self.damage_scene_on_select = False

    def LWSceneInfo(self):
        return self

    def LWItemInfo(self):
        return self

    def LWInterfaceInfo(self):
        return self

    def LWObjectInfo(self):
        # Keep the scene filename property separate from the object API.
        return self.ObjectInfo(self.paths)

    class ObjectInfo:
        def __init__(self, paths):
            self.paths = paths

        def filename(self, item):
            return self.paths.get(item)

    def first(self, kind, parent):
        if kind == self.LWI_OBJECT:
            return _PROP
        if kind == self.LWI_CAMERA:
            return _CAMERA
        return None

    def next(self, item):
        return _PARENT if item == _PROP else None

    def param(self, item, parameter, time):
        return (float(self.camera_x), 0., 0.) if item == _CAMERA else (0., 0., 0.)

    def selected_items(self):
        return self.chosen[:]

    def scene_copy(self):
        prop = self.paths[_PROP].replace("\\", "/").encode()
        current_object = str((_PROP, _PARENT).index(self.last_object)).encode()
        return (b"LWSC\n8\nCurrentFrame 17\n"
                b"LoadObjectLayer 1 10000000 \"" + prop + b"\"\n"
                b"ParentItem 10000001\nObjectMotion\nChannel 0\n{ Envelope\n3\n"
                b"Key 0 0 0 0 0 0 0 0 0\nKey 3 1.25 0 0 0 0 0 0 0\n"
                b"Key 4 2.5 0 0 0 0 0 0 0\nBehaviors 1 1\n}\n"
                + self.target_dependency
                + b"AddNullObject 10000001 Prop Parent\n"
                b"AddCamera 30000000\nCameraMotion\nChannel 0\n{ Envelope\n1\n"
                b"Key " + self.camera_x + b" 0 0 0 0 0 0 0 0\nBehaviors 1 1\n}\n"
                b"CurrentCamera 0\nCurrentObject " + current_object + b"\nGridSize " + self.grid.encode() + b"\n")

    def command(self, line):
        action, _, argument = line.partition(" ")
        if action in ("SaveSceneCopy", "SaveObjectCopy", "ReplaceWithObject"):
            argument = os.path.normpath(argument)
        self.calls.append((action, argument))
        if action == "SelectItem":
            item = int(argument, 16)
            self.on_select(item)
            self.chosen = [item]
            if item in (_PROP, _PARENT):
                self.last_object = item
            if item == _PROP and self.auto_grid:
                self.grid = "0.5"
            if item == _PROP and self.damage_scene_on_select:
                self.camera_x = b"1.5"
        elif action == "SaveSceneCopy":
            raw = self.scene_copy()
            if self.corrupt_scene and self._is_updated():
                self.corrupt_scene = False
                raw = raw.replace(b"Key 4.5 0", b"Key 1.5 0")
            if self.fail_once == action:
                self.fail_once = None
                return 0
            Path(argument).write_bytes(raw)
        elif action == "SaveObjectCopy":
            if self.chosen != [_PROP]:
                raise AssertionError("snapshot requested for the wrong item")
            raw = self.mesh
            if self.corrupt_mesh and self._is_updated():
                self.corrupt_mesh = False
                raw = _prop()
            if self.corrupt_restore and argument.endswith("-restored.lwo"):
                raw = _prop()
            Path(argument).write_bytes(raw)
        elif action == "ReplaceWithObject":
            if self.chosen != [_PROP]:
                raise AssertionError("replacement requested for the wrong item")
            self.paths[_PROP] = argument
            self.mesh = Path(argument).read_bytes()
            if self.damage_scene_on_replace:
                self.camera_x = b"1.5"
            if self.fail_once == action:
                self.fail_once = None
                return 0
        elif action == "GridSize":
            self.grid = argument
        elif action != "RefreshNow":
            raise AssertionError("Unexpected Layout command %r" % line)
        return 1

    def _is_updated(self):
        path = self.paths[_PROP]
        return "-op-" in path and not path.endswith("-before.lwo")


class AdaptiveSettingsTests(unittest.TestCase):
    def test_only_default_settings_for_the_linked_object(self):
        settings = b"SubPatchLevel 3 3\n"
        aps = b"{ APS\nVersion 1\nMethod 0\n{ VParm\n"
        for name, level in ((b"ObjectLevel", b"3"), (b"PolygonLevel", b"3"), (b"PolygonPixelSize", b"256")):
            aps += b"{ %s\n0\n{ VariantParameter\n3\n0\n{ ParameterValue\n%s\n0\n}\n}\n}\n" % (name, level)
        aps += b"}\n}\n"
        settings += b"APSDisplay\n" + aps + b"APSRender\n" + aps
        raw = b"LWSC\n8\nLoadObjectLayer 1 10000000 Prop.lwo\n" + settings
        raw += b"LoadObjectLayer 1 10000001 Other.lwo\n" + settings.replace(b"SubPatchLevel 3 3", b"SubPatchLevel 4 3")
        operandi_apply._verify_default_adaptive_settings(raw, "10000000")
        with self.assertRaisesRegex(ValueError, "Custom Layout subdivision levels"):
            operandi_apply._verify_default_adaptive_settings(raw, "10000001")


class ApplyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.shot = root / "Open Shot.lws"
        self.model = root / "Original Prop.lwo"
        self.disk_mesh = _prop()
        self.model.write_bytes(self.disk_mesh)
        self.lw = FakeLayout(self.shot, self.model)
        self.before_live = self.lw.mesh
        self.before_scene = self.lw.scene_copy()
        self.shot.write_bytes(self.before_scene.replace(b"Key 4.5 0", b"Key 1.0 0"))
        self.before_disk = self.shot.read_bytes()
        self.staged = _prop(points=_POINTS + ((0.5, 0.5, 0),), faces=((0, 1, 4), (1, 2, 3, 4)),
                            assignments=(b"Trim", b"Paint"), corner=(4, 1, 0.5, 0.25))
        self.authorized = 0

    def authorize(self):
        self.authorized += 1

    def update(self, ticket=_TICKET, model=None, private=False):
        return operandi_apply.Update(self.lw, str(self.shot), str(model or self.model), _TARGET, ticket, private=private)

    def assert_shot_preserved(self, model):
        self.assertEqual(self.lw.paths[_PROP], model)
        self.assertEqual(self.lw.chosen, [_CAMERA])
        self.assertEqual(self.lw.last_object, _PARENT)
        self.assertEqual(self.lw.curTime, 17 / 24.0)
        self.assertEqual(self.lw.undo_history, ["Camera.Position X=4.5"])
        self.assertEqual(self.lw.scene_copy(), self.before_scene.replace(
            str(self.model).replace("\\", "/").encode(), model.replace("\\", "/").encode()))
        self.assertEqual(self.model.read_bytes(), self.disk_mesh)
        self.assertEqual(self.shot.read_bytes(), self.before_disk)
        self.assertEqual(self.lw.filename, str(self.shot))

    def replacements(self):
        return [argument for action, argument in self.lw.calls if action == "ReplaceWithObject"]

    def test_repeated_updates_keep_the_unsaved_shot_and_native_shader(self):
        first = self.update()
        digests = first.apply(self.staged, self.authorize)
        self.assertEqual(digests, (wire.digest(self.lw.mesh), wire.digest(Path(first.after).read_bytes())))
        self.assertEqual(Path(first.saved).read_bytes(), self.before_live)
        self.assertIn(b"Unsaved.png", self.lw.mesh)
        self.assertFalse(Path(first.source_copy).exists())
        self.assertFalse(Path(first.new[:-4] + "-verified.lwo").exists())
        self.assertTrue(Path(first.backup).exists())
        mesh.verify_mesh(self.staged, self.lw.mesh)
        self.assert_shot_preserved(first.new)

        second = self.update("b" * 32, model=first.new)
        second.apply(self.disk_mesh, self.authorize)
        mesh.verify_mesh(self.disk_mesh, self.lw.mesh)
        self.assertIn(b"Unsaved.png", self.lw.mesh)
        self.assert_shot_preserved(second.new)
        self.assertEqual(self.replacements(), [first.new, second.new])
        self.assertEqual(self.authorized, 2)

    def test_blocks_a_linked_skeleton_before_authorization_or_replacement(self):
        self.lw.target_dependency = b"AddBone 40000000\n"
        update = self.update()
        with self.assertRaisesRegex(ValueError, "skeleton"):
            update.apply(self.staged, self.authorize)
        self.assertEqual(self.authorized, 0)
        self.assertEqual(self.replacements(), [])
        self.assertFalse(Path(update.new).exists())
        self.lw.target_dependency = b""
        self.assert_shot_preserved(str(self.model))

    def test_blocks_a_failed_scene_copy_before_authorization_or_replacement(self):
        self.lw.fail_once = "SaveSceneCopy"
        update = self.update()
        with self.assertRaisesRegex(ValueError, "refused SaveSceneCopy"):
            update.apply(self.staged, self.authorize)
        self.assertEqual(self.authorized, 0)
        self.assertEqual(self.replacements(), [])
        self.assertFalse(Path(update.new).exists())
        self.assert_shot_preserved(str(self.model))

    def test_cancel_restores_selection_and_leaves_the_live_object_alone(self):
        def cancel():
            raise ValueError("Update cancelled")

        update = self.update()
        with self.assertRaisesRegex(ValueError, "Update cancelled"):
            update.apply(self.staged, cancel)
        self.assertEqual(self.replacements(), [])
        self.assertFalse(Path(update.new).exists())
        self.assertFalse(Path(update.source_copy).exists())
        self.assertEqual(self.lw.mesh, self.before_live)
        self.assert_shot_preserved(str(self.model))

    def test_cancel_during_final_selection_stops_before_replacement(self):
        selected_prop = 0

        def on_select(item):
            nonlocal selected_prop
            selected_prop += item == _PROP

        def authorize():
            if selected_prop == 2:
                raise ValueError("Update cancelled during selection")

        self.lw.on_select = on_select
        update = self.update()
        with self.assertRaisesRegex(ValueError, "cancelled during selection"):
            update.apply(self.staged, authorize)
        self.assertEqual(self.replacements(), [])
        self.assertEqual(self.lw.mesh, self.before_live)
        self.assert_shot_preserved(str(self.model))

    def test_verify_current_keeps_new_camera_and_shader_edits(self):
        self.lw.camera_x = b"6.75"
        self.lw.mesh = _prop(native=True, color=b"Green", image=b"New.png", smooth=0.7)
        camera_and_mesh = (self.lw.scene_copy(), self.lw.mesh)
        update = self.update()
        update.verify_current()
        self.assertEqual((self.lw.scene_copy(), self.lw.mesh), camera_and_mesh)
        self.assertEqual(self.lw.chosen, [_CAMERA])
        self.assertEqual(self.lw.last_object, _PARENT)
        self.assertEqual(self.lw.curTime, 17 / 24.0)
        self.assertEqual(self.lw.undo_history, ["Camera.Position X=4.5"])
        self.assertFalse(Path(update.source_copy).exists())
        self.assertFalse(Path(update.saved).exists())
        self.assertEqual(self.replacements(), [])
        self.assertNotIn(("RefreshNow", ""), self.lw.calls)

    def test_private_probe_restores_grid_and_verifies_all_scene_rows(self):
        self.lw.auto_grid = True
        original = self.lw.scene_copy()
        update = self.update(private=True)
        update.verify_current()
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual([float(arg) for action, arg in self.lw.calls if action == "GridSize"], [0.4, 0.2])
        self.assertEqual(self.lw.scene_copy(), original)
        self.assertEqual(self.replacements(), [])
        self.assertFalse(Path(update.source_copy).exists())
        self.assertFalse(Path(update.after[:-4] + "-checked.lws").exists())

    def test_private_failed_probe_restores_grid(self):
        self.lw.auto_grid = True
        self.lw.mesh = _prop(native=True, corner=(0, 0, 0.5, 0.25))
        with self.assertRaisesRegex(ValueError, "per-corner seams"):
            self.update(private=True).verify_current()
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual(self.lw.chosen, [_CAMERA])
        self.assertEqual(self.lw.last_object, _PARENT)
        self.assertEqual(self.replacements(), [])

    def test_private_probe_refuses_if_selecting_changes_another_pose(self):
        self.lw.auto_grid = True
        self.lw.damage_scene_on_select = True
        with self.assertRaisesRegex(ValueError, "pose changed"):
            self.update(private=True).verify_current()
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual(self.lw.chosen, [_CAMERA])
        self.assertEqual(self.replacements(), [])

    def test_private_cancel_restores_grid_before_replacement(self):
        self.lw.auto_grid = True
        def cancel():
            raise ValueError("cancelled")
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.update(private=True).apply(self.staged, cancel)
        self.assertEqual(self.lw.grid, "0.2")
        self.assertEqual(self.lw.chosen, [_CAMERA])
        self.assertEqual(self.lw.last_object, _PARENT)
        self.assertEqual(self.replacements(), [])

    def test_verify_current_refuses_a_live_uv_edit_and_restores_selection(self):
        self.lw.mesh = _prop(native=True, corner=(0, 0, 0.5, 0.25))
        update = self.update()
        with self.assertRaisesRegex(ValueError, "per-corner seams"):
            update.verify_current()
        self.assertEqual(self.replacements(), [])
        self.assertFalse(Path(update.source_copy).exists())
        self.assertFalse(Path(update.saved).exists())
        self.assert_shot_preserved(str(self.model))

    def test_verify_current_refuses_if_the_selection_cannot_be_restored(self):
        def on_select(item):
            if item == _CAMERA:
                raise ValueError("Cannot restore camera selection")

        self.lw.on_select = on_select
        update = self.update()
        with self.assertRaisesRegex(ValueError, "Cannot restore camera selection"):
            update.verify_current()
        self.assertEqual(self.replacements(), [])
        self.assertFalse(Path(update.source_copy).exists())
        self.assertFalse(Path(update.saved).exists())

    def assert_recovery(self, failure):
        update = self.update()
        with self.assertRaisesRegex(operandi_apply.RestoreError, "Previous shape restored.*" + failure):
            update.apply(self.staged, self.authorize)
        self.assertEqual(self.authorized, 1)
        self.assertEqual(self.replacements(), [update.new, update.saved])
        self.assertEqual(self.lw.mesh, self.before_live)
        self.assertIn(b"Key 4.5 0", Path(update.backup).read_bytes())
        self.assert_shot_preserved(update.saved)

    def test_recovers_after_changed_mesh_readback(self):
        self.lw.corrupt_mesh = True
        self.assert_recovery("point positions")

    def test_recovers_after_live_command_reports_failure_after_swap(self):
        self.lw.fail_once = "ReplaceWithObject"
        self.assert_recovery("refused ReplaceWithObject")

    def test_recovers_when_scene_readback_changes_a_camera_key(self):
        self.lw.corrupt_scene = True
        self.assert_recovery("changed other shot data")

    def test_reports_the_backup_when_failed_swap_changes_a_real_camera_key(self):
        self.lw.damage_scene_on_replace = True
        self.lw.fail_once = "ReplaceWithObject"
        update = self.update()
        with self.assertRaisesRegex(operandi_apply.RestoreError,
                                    "Could not verify recovery.*changed other shot data") as result:
            update.apply(self.staged, self.authorize)
        self.assertIn(update.backup, str(result.exception))
        self.assertIn(b"Key 4.5 0", Path(update.backup).read_bytes())
        self.assertIn(b"Key 1.5 0", self.lw.scene_copy())
        self.assertEqual(self.replacements(), [update.new, update.saved])

    def test_recovery_stops_before_replacing_an_item_if_the_session_changed(self):
        update = self.update()
        update.valid = lambda: not self.lw._is_updated()
        with self.assertRaisesRegex(operandi_apply.RestoreError, "session changed") as result:
            update.apply(self.staged, self.authorize)
        self.assertIn(update.backup, str(result.exception))
        self.assertTrue(Path(update.backup).exists())
        self.assertEqual(self.replacements(), [update.new])

    def test_reports_unverified_recovery_if_restored_readback_also_differs(self):
        self.lw.corrupt_mesh = True
        self.lw.corrupt_restore = True
        update = self.update()
        with self.assertRaisesRegex(operandi_apply.RestoreError, "Could not verify recovery") as result:
            update.apply(self.staged, self.authorize)
        self.assertIn(update.backup, str(result.exception))
        self.assertEqual(self.replacements(), [update.new, update.saved])
