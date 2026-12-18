"""One explicit Mac setup action, never touching the system clipboard in tests."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from host_recipe import KIT
sys.path.insert(0, str(KIT))
import lwo_link
from lwo_link import layout_setup as setup


class SetupTests(unittest.TestCase):
    @unittest.skipIf(sys.version_info < (3, 11), "Panel manifest needs tomllib")
    def test_menu_and_new_scene_open_one_panel(self):
        import tomllib
        manifest = tomllib.loads((KIT.parent / "kit.toml").read_text(encoding="utf8"))
        self.assertEqual(manifest["permissions"]["programs"], ["pbcopy"])
        self.assertEqual(manifest["menu"][0]["command"], "lwo_link.show")
        commands = {c["name"]: c.get("args", []) for c in manifest["python"]["command"]}
        panels = {p["id"]: {b["label"]: b["command"] for b in p["button"]}
                  for p in manifest["panel"]}
        for name in ("show", "copySetup"):
            self.assertEqual(commands[name], [])
            self.assertTrue(callable(getattr(lwo_link, name)))
        self.assertEqual(panels["live"]["Copy Layout Setup"], "lwo_link.copySetup")
        self.assertEqual(panels["newScene"]["Send to Layout…"], "lwo_link.show")
        self.assertIn("kit.lwo_link.newScene", panels["live"]["New Layout Scene…"])

    def installed(self, name):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        directory = Path(folder.name) / name
        directory.mkdir()
        for module in setup.FILES:
            (directory / module).touch()
        return directory

    @unittest.skipUnless(os.name == "posix", "Mac installation path")
    def test_paste_is_one_layout_command_with_spaces_and_no_shell(self):
        layout = self.installed("Application Support (QA)")
        op = Mock()
        with patch.dict(sys.modules, {"operandi": op}), patch.object(setup, "LAYOUT", layout), \
                patch.object(sys, "platform", "darwin"), patch.object(subprocess, "run") as run:
            lwo_link.copySetup()
            expected = ("AddPlugins " + str(layout / "OperandiOpen.py")).encode("ascii")
            run.assert_called_once_with(["/usr/bin/pbcopy"], input=expected, check=True, timeout=3)
            self.assertIn("Command Input", op.panel_set.call_args.args[2])
            run.side_effect = subprocess.TimeoutExpired("pbcopy", 3)
            with self.assertRaisesRegex(setup.LinkError, "Add Plug-ins"):
                lwo_link.copySetup()
            self.assertIn(str(layout), op.panel_set.call_args.args[2])

    def test_missing_helper_unsupported_platform_or_unsafe_name_never_copy(self):
        layout = self.installed("Kit")
        (layout / "operandi_pulse.py").unlink()
        with patch.object(subprocess, "run") as copy:
            with patch.object(sys, "platform", "win32"):
                with self.assertRaisesRegex(setup.LinkError, "Send to New Revision"):
                    setup.copy_setup()
            with patch.object(sys, "platform", "darwin"), patch.object(setup, "LAYOUT", layout):
                with self.assertRaisesRegex(setup.LinkError, "Reinstall"):
                    setup.copy_setup()
            if os.name == "posix":
                for name in ("Bad\nName", "Bad;Name", "Bad☃Name"):
                    with patch.object(sys, "platform", "darwin"), \
                            patch.object(setup, "LAYOUT", self.installed(name)):
                        with self.assertRaisesRegex(setup.LinkError, "Add Plug-ins"):
                            setup.copy_setup()
            copy.assert_not_called()
