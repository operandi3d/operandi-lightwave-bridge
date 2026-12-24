"""LightWave Bridge kit, both sides, with stand-ins for Operandi and Layout."""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "kits" / "lightwave_bridge"
sys.path.insert(0, str(ROOT / "python"))
from lightwave_bridge import bridge, messages  # noqa: E402


class FakeOperandi:
    """The parts of operandi the kit uses. A mesh's export is its "shape"."""

    def __init__(self):
        self.meshes = {}
        self.tag_values = {}
        self.mark, self.undo, self.redo = 0, [], []
        self.scene = {"name": "Robot.opscene", "path": None, "modified": False}

    def add(self, id, name, shape="cube", selected=True):
        self.meshes[id] = {"name": name, "shape": shape, "selected": selected}

    def items(self, tag=None, value=None):
        out = []
        for id, m in self.meshes.items():
            tags = dict(self.tag_values.get(id, {}))
            if tag and tag not in tags:
                continue
            out.append({"id": id, "name": m["name"], "kind": "mesh", "parent": None,
                        "visible": True, "selected": m["selected"], "tags": tags})
        return out

    def set_tag(self, item, kind, value):
        self.tag_values.setdefault(item, {})[kind] = value
        self.edit()

    def export_file(self, path, format=None, items=None, local=False, selected=False):
        assert format == "lwo3" and len(items) == 1
        Path(path).write_text("LWO3 " + self.meshes[items[0]]["shape"])
        return list(self.meshes[items[0]].get("notes", []))

    def history(self):
        return {"mark": self.mark, "undo": list(self.undo), "redo": list(self.redo)}

    def edit(self):
        self.mark += 1
        self.undo.append(self.mark)
        self.redo = []

    def scene_file(self):
        return self.scene

    def project_paths(self):
        return None


class Folders(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        os.environ["OPERANDI_LIGHTWAVE_BRIDGE"] = str(base / "bridge")
        self.home = base / "home"
        self.home.mkdir()
        self._home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)

    def tearDown(self):
        os.environ.pop("OPERANDI_LIGHTWAVE_BRIDGE")
        if self._home is not None:
            os.environ["HOME"] = self._home
        self.temp.cleanup()

    def requests(self):
        folder = messages.root() / "inbox"
        out = []
        for p in sorted(folder.glob("*.json")):
            out.append(json.loads(p.read_text()))
            p.unlink()
        return out


class SendTests(Folders):
    def test_each_mesh_gets_its_own_file_named_after_it(self):
        host = FakeOperandi()
        host.add(1, "Body")
        host.add(2, "Head")
        self.assertEqual(bridge.send(host), "Sent 2 meshes to Layout")
        folder = self.home / "Documents" / "Operandi LightWave" / "Robot"
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["Body.lwo", "Head.lwo"])
        self.assertEqual(host.tag_values[1][bridge.TAG], str(folder / "Body.lwo"))
        [req] = self.requests()
        self.assertEqual(req["action"], "add")
        self.assertEqual(len(req["objects"]), 2)

    def test_nothing_selected_is_refused_and_writes_nothing(self):
        host = FakeOperandi()
        host.add(1, "Body", selected=False)
        with self.assertRaises(bridge.BridgeError):
            bridge.send(host)
        self.assertEqual(self.requests(), [])
        self.assertEqual(host.tag_values, {})

    def test_same_names_get_numbers(self):
        host = FakeOperandi()
        host.add(1, "Leg")
        host.add(2, "Leg")
        bridge.send(host)
        names = sorted(Path(v[bridge.TAG]).name for v in host.tag_values.values())
        self.assertEqual(names, ["Leg 2.lwo", "Leg.lwo"])

    def test_sending_again_reuses_the_file(self):
        host = FakeOperandi()
        host.add(1, "Body")
        bridge.send(host)
        first = host.tag_values[1][bridge.TAG]
        host.meshes[1]["shape"] = "beveled cube with more polygons"
        bridge.send(host)
        self.assertEqual(host.tag_values[1][bridge.TAG], first)
        self.assertIn("more polygons", Path(first).read_text())
        self.assertEqual(len(list(Path(first).parent.iterdir())), 1, "no stray files")

    def test_unsafe_characters_leave_the_file_name(self):
        self.assertEqual(bridge.safe_name('a/b:c*"d'), "a_b_c_d")
        self.assertEqual(bridge.safe_name("..."), "Mesh")


class NotesTests(Folders):
    def test_lost_material_settings_are_reported_once(self):
        host = FakeOperandi()
        lost = "Red: Alpha omitted, LightWave's Principled BSDF has no matching input"
        host.add(1, "Crate")
        host.add(2, "Lid")
        for id in (1, 2):
            host.meshes[id]["notes"] = [lost, "Red: external Color image on UV map 'UV'"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            text = bridge.send(host)
        self.assertIn("didn't carry over", text)
        self.assertEqual(out.getvalue().count("Alpha omitted"), 1)
        self.assertNotIn("external Color image", out.getvalue())

    def test_nothing_lost_says_nothing(self):
        host = FakeOperandi()
        host.add(1, "Crate")
        self.assertEqual(bridge.send(host), "Sent 1 mesh to Layout")


class UpdateTests(Folders):
    def sent(self):
        host = FakeOperandi()
        host.add(1, "Body")
        host.add(2, "Head")
        bridge.send(host)
        self.requests()
        return host

    def test_only_changed_meshes_go(self):
        host = self.sent()
        host.meshes[2]["shape"] = "head with an added edge loop"
        self.assertEqual(bridge.update(host), "Updated 1 mesh in Layout")
        [req] = self.requests()
        self.assertEqual(req["action"], "update")
        self.assertEqual([Path(o).name for o in req["objects"]], ["Head.lwo"])

    def test_unchanged_sends_nothing(self):
        host = self.sent()
        self.assertEqual(bridge.update(host), "Layout is up to date")
        self.assertEqual(self.requests(), [])

    def test_reload_all_sends_every_mesh(self):
        host = self.sent()
        bridge.update(host, force=True)
        [req] = self.requests()
        self.assertEqual(len(req["objects"]), 2)


class AutoUpdateTests(Folders):
    def test_waits_for_the_history_to_settle_then_updates_once(self):
        host = FakeOperandi()
        host.add(1, "Body")
        bridge.send(host)
        self.requests()
        auto = bridge.AutoUpdate(host)
        host.meshes[1]["shape"] = "moved points"
        host.edit()
        self.assertIsNone(auto.tick(), "still moving")
        self.assertEqual(auto.tick(), "Updated 1 mesh in Layout")
        self.assertIsNone(auto.tick(), "nothing new")
        self.assertEqual(len(self.requests()), 1)

    def test_undo_counts_as_a_change(self):
        host = FakeOperandi()
        host.add(1, "Body")
        bridge.send(host)
        self.requests()
        auto = bridge.AutoUpdate(host)
        host.meshes[1]["shape"] = "undone shape"
        host.redo.append(host.undo.pop())  # Undo: the mark stays
        auto.tick()
        self.assertEqual(auto.tick(), "Updated 1 mesh in Layout")

    def test_off_does_nothing(self):
        host = FakeOperandi()
        host.add(1, "Body")
        bridge.send(host)
        self.requests()
        auto = bridge.AutoUpdate(host)
        host.meshes[1]["shape"] = "x"
        host.edit()
        auto.tick(False)
        self.assertIsNone(auto.tick(False))
        self.assertEqual(self.requests(), [])


class StartTests(unittest.TestCase):
    """start(kit) must hand operandi.every the kit's id: the real every()
    passes it to the app, which takes only text, and drops the tick
    silently otherwise."""

    def test_timer_gets_the_kit_id(self):
        import lightwave_bridge
        calls = []

        class Timer:
            def stop(self):
                calls.append("stop")

        def every(seconds, fn, label="Kit", kit=None):
            if kit is not None and not isinstance(kit, str):
                raise TypeError("kit must be the kit's id")
            calls.append((seconds, fn, kit))
            return Timer()

        fake = types.SimpleNamespace(every=every)
        kit = types.SimpleNamespace(id="lightwave_bridge", name="LightWave Bridge")
        saved = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        try:
            lightwave_bridge.start(kit)
            lightwave_bridge.stop()
        finally:
            if saved is None:
                sys.modules.pop("operandi")
            else:
                sys.modules["operandi"] = saved
        self.assertEqual(calls[0][2], "lightwave_bridge")
        self.assertIs(calls[0][1], lightwave_bridge._tick)
        self.assertEqual(calls[1], "stop")


class FakeLayout:
    """lwsdk as the companion uses it: objects with files, a selection and
    the three commands."""

    LWI_OBJECT = 1
    AFUNC_OK = 0

    def __init__(self):
        self.objects = {}  # item -> filename
        self.selection = []
        self.log = []
        self.next_id = 0x10000000

    def command(self, line):
        self.log.append(line)
        verb, _, arg = line.partition(" ")
        if verb == "LoadObject":
            self.next_id += 1
            self.objects[self.next_id] = arg
            self.selection = [self.next_id]
        elif verb == "ReplaceWithObject":
            assert len(self.selection) == 1
            self.objects[self.selection[0]] = arg
        elif verb == "SelectItem":
            self.selection = [int(arg, 16)]
        elif verb == "AddToSelection":
            self.selection.append(int(arg, 16))
        elif verb == "RemoveFromSelection":
            self.selection.remove(int(arg, 16))
        else:
            return 0
        return 1

    def LWItemInfo(self):
        ids = sorted(self.objects)
        layout = self

        class Info:
            def first(self, kind, parent):
                return ids[0] if ids else None

            def next(self, item):
                i = ids.index(item) + 1
                return ids[i] if i < len(ids) else None
        return Info()

    def LWObjectInfo(self):
        objects = self.objects

        class Info:
            def filename(self, item):
                return objects[item]
        return Info()

    def LWInterfaceInfo(self):
        selection = self.selection

        class Info:
            def selected_items(self):
                return list(selection)
        return Info()


def load_companion(fake):
    sys.modules["lwsdk"] = fake
    for name in ("IMaster", "IGeneric"):
        setattr(fake, name, object)
    path = ROOT / "layout" / "OperandiBridge.py"
    module = types.ModuleType("OperandiBridge")
    module.__file__ = str(path)
    source = path.read_text().split("class OperandiBridgeMaster")[0]
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


class CompanionTests(Folders):
    def setUp(self):
        super().setUp()
        self.layout = FakeLayout()
        self.companion = load_companion(self.layout)
        self.objects = Path(self.temp.name) / "objects"
        self.objects.mkdir()

    def obj(self, name):
        path = self.objects / name
        path.write_text("LWO3")
        return str(path)

    def run_request(self, action, objects):
        name = messages.request(action, objects)
        self.companion.poll()
        [reply] = messages.replies()
        self.assertEqual(reply["name"], name)
        return reply

    def test_add_loads_then_add_again_reloads_into_the_same_item(self):
        body = self.obj("Body.lwo")
        reply = self.run_request("add", [body])
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["message"], "Layout: added 1")
        [item] = self.layout.objects
        self.run_request("add", [body])
        self.assertEqual(list(self.layout.objects), [item], "no second item")
        self.assertIn("ReplaceWithObject " + body, self.layout.log)

    def test_update_reloads_every_item_using_the_file_and_keeps_the_selection(self):
        body = self.obj("Body.lwo")
        self.run_request("add", [body])
        self.run_request("add", [self.obj("Hat.lwo")])
        hat = self.layout.selection[0]
        self.layout.command("LoadObject " + body)  # a second copy of the body
        self.layout.command("SelectItem %08x" % hat)
        reply = self.run_request("update", [body])
        self.assertEqual(reply["message"], "Layout: updated 1")
        self.assertEqual(sum(1 for l in self.layout.log if l.startswith("Replace")), 2)
        self.assertEqual(self.layout.selection, [hat])

    def test_update_of_a_deleted_item_says_so(self):
        reply = self.run_request("update", [self.obj("Gone.lwo")])
        self.assertTrue(reply["ok"])
        self.assertIn("not in this Layout scene", reply["message"])

    def test_missing_file_is_an_error_reply(self):
        reply = self.run_request("add", [str(self.objects / "nope.lwo")])
        self.assertFalse(reply["ok"])
        self.assertIn("Can't find", reply["message"])

    def test_requests_are_taken_in_order_and_removed(self):
        a, b = self.obj("A.lwo"), self.obj("B.lwo")
        messages.request("add", [a])
        messages.request("add", [b])
        self.companion.poll()
        self.assertEqual([l.split("/")[-1] for l in self.layout.log
                          if l.startswith("LoadObject")], ["A.lwo", "B.lwo"])
        self.assertEqual(messages.layout_waiting(), [])
        self.assertEqual(len(messages.replies()), 2)

    def test_windows_paths_match(self):
        self.assertTrue(self.companion._same("C:\\Objects\\Body.lwo", "C:/Objects/Body.lwo")
                        or os.name != "nt")
        self.assertTrue(self.companion._same("Objects/Body.lwo", "/abs/Objects/Body.lwo"))


if __name__ == "__main__":
    unittest.main()
