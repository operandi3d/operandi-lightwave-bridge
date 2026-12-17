"""Runtime verifier tests with original, local LWSC 8 scene text."""
import ctypes
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kits/lwo_link/layout"))
from operandi_shot_check import _win_file_key, check_scene, compare_scenes, repoint


ORIGINAL = b"""LWSC
8
CurrentFrame 9
Plugin GlobalIlluminationHandler 1 Example
LoadObjectLayer 1 10000000 imaginary.lwo
CurrentObject 99
Key 1 0 0 0 0 0 0 0 0
EndPlugin
LoadObjectLayer 1 10000001 elsewhere.lwo
AddBone 40000001
BoneName Example Root
ParentItem 10000001
EndBones
AddNullObject 10000002 Goal
LoadObjectLayer 1 10000000 "Hero prop.lwo"
ObjectMotion
Channel 0
{ Envelope
  1
  Key 0.15 0 0 0 0 0 0 0.44975013881177117181 0
  Behaviors 1 1
}
ParentItem 10000002
Plugin MeshDeformerHandler 1 _Morphing
{ Morphing
  MorphTarget 0
}
EndPlugin
PluginEnabled 0
Plugin MeshDeformerHandler 2 _Bones
EndPlugin
Plugin MeshModifierHandler 3 _Subdivision
EndPlugin
Plugin PrimitiveHandler 1 MeshPrimitive
EndPlugin
AddCamera 30000000
CurrentObject 1
CurrentCamera 0
"""

LOAD = b'LoadObjectLayer 1 10000000 "Hero prop.lwo"'


class OpenShotCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.directory = root / "Scenes"
        self.directory.mkdir()
        self.source = self.directory / "Hero prop.lwo"
        self.revision = self.directory / "New hero.lwo"
        for path in (self.source, self.revision, self.directory / "elsewhere.lwo"):
            path.touch()
        self.revised = ORIGINAL.replace(b'"Hero prop.lwo"', b'"New hero.lwo"')

    def check(self, raw=ORIGINAL, target="10000000"):
        return check_scene(raw, str(self.directory), target, str(self.source))

    def compare(self, after):
        return compare_scenes(
            ORIGINAL, after, str(self.directory), "10000000", str(self.source), str(self.revision)
        )

    def recover(self, raw=ORIGINAL, copy=None):
        return repoint(
            raw, str(self.directory), "10000000", str(self.source), str(copy or self.revision)
        )

    def test_previous_current_object_counts_nulls_and_ignores_plugin_payload(self):
        self.assertEqual(self.check(), "10000002")
        self.assertEqual(self.check(ORIGINAL.replace(b"CurrentObject 1\n", b"CurrentObject 2\n")),
                         "10000000")
        self.assertIsNone(self.check(ORIGINAL.replace(b"CurrentObject 1\n", b"")))
        self.assertEqual(self.check(target=0x10000000), "10000002")

    def test_requires_unique_expected_use_and_layer(self):
        for altered in (
            LOAD.replace(b" 1 ", b" 2 "),
            LOAD + b'\nLoadObjectLayer 1 10000003 "Hero prop.lwo"',
            LOAD.replace(b"10000000", b"10000004"),
            LOAD.replace(b'"Hero prop.lwo"', b"elsewhere.lwo"),
        ):
            with self.subTest(altered=altered), self.assertRaisesRegex(ValueError, "Send to New Revision"):
                self.check(ORIGINAL.replace(LOAD, altered))

    def test_refuses_file_alias_and_ambiguous_relative_path(self):
        alias = self.directory / "Alias.lwo"
        os.link(self.source, alias)
        duplicate = LOAD + b"\nLoadObjectLayer 1 10000003 Alias.lwo"
        with self.assertRaisesRegex(ValueError, "single use"):
            self.check(ORIGINAL.replace(LOAD, duplicate))
        (self.directory.parent / self.source.name).touch()
        with self.assertRaisesRegex(ValueError, "duplicate object file"):
            self.check()

    def test_global_lighting_cache_after_the_last_prop_is_not_a_deformer(self):
        lighting = b"RadiosityCacheModulus 1\nRadiosityCacheFilePath Radiosity/radiosity.cache\n"
        self.assertEqual(self.check(ORIGINAL.replace(b"AddCamera", lighting + b"AddCamera")), "10000002")

    def test_refuses_target_dependencies_with_unrelated_rig_present(self):
        for before, after, problem in (
            (b"EndBones", b"EndBones\n{ GE_Expression_Lib\n 1\n Expression X\n}", "expressions"),
            (b"EndBones", b"EndBones\nPlugin ChannelHandler 1 Formula\nEndPlugin", "channel plug-in"),
            (LOAD, LOAD + b"\nAddBone 40000000", "skeleton"),
            (LOAD, LOAD + b"\nUseBonesFrom 10000001", "shared Layout skeleton"),
            (LOAD, LOAD + b"\nPointCache foo.mdd", "point cache"),
            (b"EndBones", b"EndBones\nMorphTarget 10000000", "participates in a Layout morph"),
            (b"EndBones", b"EndBones\nPlugin CustomObjHandler 1 Unknown\n"
             b"MorphTarget 10000000\nEndPlugin", "participates in a Layout morph"),
            (b"PluginEnabled 0", b"PluginEnabled 1", "unsupported mesh deformation"),
            (b"PluginEnabled 0", b"PluginEnabled 0\nPlugin MeshDeformerHandler 9 MD_Plug\nEndPlugin",
             "unsupported mesh deformation"),
            (b"EndBones", b"EndBones\nPlugin InstancerHandler 1 Example\nEndPlugin", "instancing"),
            (b"EndBones", b"EndBones\nPlugin MeshDeformerHandler 1 _Morphing\n"
             b"{ Morphing\n  MorphTarget 10000000\n}\nEndPlugin", "participates in a Layout morph"),
        ):
            with self.subTest(after=after), self.assertRaisesRegex(ValueError, problem):
                self.check(ORIGINAL.replace(before, after))

    def test_compare_allows_only_one_path_and_small_key_roundoff(self):
        self.compare(self.revised)
        absolute = self.reference(self.revision)
        self.compare(self.revised.replace(b'"New hero.lwo"', absolute))
        rounded = self.revised.replace(b"0.44975013881177117181", b"0.44975013881177122732")
        self.compare(rounded)
        for before, after in (
            (b"CurrentObject 1", b"CurrentObject 2"),
            (b"ParentItem 10000002", b"ParentItem 10000001"),
            (b"CurrentFrame 9", b"CurrentFrame 10"),
            (b"CurrentCamera 0", b"CurrentCamera 1"),
            (b"AddBone 40000001", b"AddBone 40000002"),
            (b"0.44975013881177117181", b"0.44975013881377117181"),
            (b"Key 0.15 0", b"Key 0.1500000000001 0"),
            (b"Key 0.15 0", b"Key 0.15 0.0000000000001"),
            (b"Key 0.15", b"Key 0.25"),
            (b"Key 1 0", b"Key 1.0000000000001 0"),
        ):
            with self.subTest(after=after), self.assertRaisesRegex(ValueError, "other shot data"):
                self.compare(self.revised.replace(before, after))
        with self.assertRaisesRegex(ValueError, "single use"):
            self.compare(ORIGINAL)

    def reference(self, path):
        absolute = path.as_posix()
        serialized = absolute if os.name == "nt" else ":" + absolute.lstrip("/")
        return b'"' + serialized.encode("utf-8") + b'"'

    def test_repoint_preserves_all_bytes_outside_selected_path(self):
        original = ORIGINAL.replace(b'"Hero prop.lwo"', self.reference(self.source))
        original = original.replace(b"\n", b"\r\n")
        recovery = self.recover(original)
        self.assertEqual(recovery, original.replace(self.reference(self.source),
                                                    self.reference(self.revision)))
        self.assertEqual(check_scene(recovery, str(self.directory), "10000000", str(self.revision)),
                         "10000002")
        outside = self.directory.parent / "Copy.lwo"
        outside.touch()
        with self.assertRaisesRegex(ValueError, "beside the linked object"):
            self.recover(copy=outside)

    def test_rejects_malformed_snapshot(self):
        for malformed in (
            ORIGINAL.replace(b"LWSC\n8", b"LWSC\n3"),
            ORIGINAL.replace(b"CurrentObject 1\n", b"CurrentObject 1\nCurrentObject 2\n"),
            ORIGINAL.replace(b"CurrentObject 1\n", b"CurrentObject 4\n"),
            ORIGINAL.replace(b"EndPlugin\n", b"", 1),
            ORIGINAL.replace(b"AddNullObject 10000002", b"AddNullObject 10000000"),
            ORIGINAL + b"\n}\n",
        ):
            with self.subTest(malformed=malformed[-70:]), self.assertRaisesRegex(ValueError, "New Revision"):
                self.check(malformed)


class WindowsIdentityTests(unittest.TestCase):
    def test_opened_identity_matches_hard_link_and_resolved_junction(self):
        paths = {
            r"C:\Scenes\Mesh.lwo": (1, r"\\?\C:\Scenes\Mesh.lwo", 5),
            r"C:\Scenes\Hard link.lwo": (2, r"\\?\C:\Scenes\Hard link.lwo", 5),
            r"C:\Junction\Mesh.lwo": (3, r"\\?\C:\Scenes\Mesh.lwo", 5),
            r"C:\Scenes\Different.lwo": (4, r"\\?\C:\Scenes\Different.lwo", 6),
            r"C:\Remote\Mesh.lwo": (5, r"\\?\UNC\server\share\Mesh.lwo", 7),
            r"C:\Scenes\Unknown.lwo": (6, r"\\?\C:\Scenes\Unknown.lwo", 0),
        }
        by_handle = {values[0]: values for values in paths.values()}
        kernel = Mock()

        def canonical(handle, buffer, length, flags):
            path = by_handle[handle][1]
            if buffer is None:
                return len(path) + 1
            buffer.value = path
            return len(path)

        def identity(handle, info_class, pointer, length):
            self.assertEqual(info_class, 18)
            self.assertEqual(length, 24)
            pointer._obj.volume = 17
            pointer._obj.file_id[15] = by_handle[handle][2]
            return 1

        kernel.CreateFileW.side_effect = lambda path, *args: paths[path][0]
        kernel.GetFinalPathNameByHandleW.side_effect = canonical
        kernel.GetFileInformationByHandleEx.side_effect = identity
        with patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
            original = _win_file_key(r"C:\Scenes\Mesh.lwo")
            self.assertEqual(original, _win_file_key(r"C:\Scenes\Hard link.lwo"))
            self.assertEqual(original, _win_file_key(r"C:\Junction\Mesh.lwo"))
            self.assertNotEqual(original, _win_file_key(r"C:\Scenes\Different.lwo"))
            with self.assertRaisesRegex(ValueError, "local Windows volume"):
                _win_file_key(r"C:\Remote\Mesh.lwo")
            with self.assertRaisesRegex(ValueError, "verify object file identity"):
                _win_file_key(r"C:\Scenes\Unknown.lwo")
        self.assertEqual([call.args[0] for call in kernel.CloseHandle.call_args_list],
                         [1, 2, 3, 4, 5, 6])
