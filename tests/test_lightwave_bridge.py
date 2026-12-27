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
        self.parents = {}
        self.exported = []
        self.puts = []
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
            out.append({"id": id, "name": m["name"], "kind": "mesh",
                        "parent": self.parents.get(id),
                        "visible": True, "selected": m["selected"], "tags": tags})
        return out

    def set_tag(self, item, kind, value):
        self.tag_values.setdefault(item, {})[kind] = value
        self.edit()

    def put_items(self, entries, label="Put Items", instances=False):
        for entry in entries:
            assert set(entry) == {"item", "tags"}
            self.tag_values.setdefault(entry["item"], {}).update(entry["tags"])
        self.puts.append(label)
        self.edit()
        return [entry["item"] for entry in entries]

    def export_file(self, path, format=None, items=None, local=False, selected=False,
                    sync=True):
        assert format == "lwo3" and len(items) == 1 and sync is False
        self.exported.append(items[0])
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


class Watching(FakeOperandi):
    """An Operandi with change events (operandi.on) and a progress window."""

    def __init__(self, cancel_after=None):
        super().__init__()
        self.handlers = {}
        self.steps = []
        self.cancel_after = cancel_after

    def on(self, kind, fn, items=None, what=None, kit=None):
        self.handlers[kind] = fn
        handlers = self.handlers

        class Handle:
            def close(self):
                handlers.pop(kind, None)
        return Handle()

    def tell(self, kind, cause="edit", **event):
        event.update(kind=kind, cause=cause)
        self.handlers[kind](event)

    def changed(self, id, *what, cause="edit"):
        self.tell("item_changed", cause=cause, items=[{"id": id, "what": list(what)}])

    def progress(self, title, total=None):
        host = self

        class Bar:
            cancelled = False

            def __enter__(self):
                return self

            def __exit__(self, *error):
                return False

            def set(self, done, text=""):
                host.steps.append(text)
                if host.cancel_after is not None and len(host.steps) >= host.cancel_after:
                    self.cancelled = True
        return Bar()


class Folders(unittest.TestCase):
    def setUp(self):
        messages.forget()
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
        """The requests sent, taken and answered as Layout would."""
        folder = messages.root() / "inbox"
        out = []
        for p in sorted(folder.glob("*.json")):
            out.append(json.loads(p.read_text()))
            p.unlink()
        messages.forget()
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

    def test_new_meshes_are_tagged_in_one_edit(self):
        host = FakeOperandi()
        for n in range(1, 6):
            host.add(n, "Part %d" % n)
        bridge.send(host)
        self.assertEqual(host.puts, ["Link to LightWave"])
        self.assertEqual(len(host.undo), 1)
        host.meshes[3]["shape"] = "changed"
        bridge.send(host)
        self.assertEqual(host.puts, ["Link to LightWave"], "no tags to set again")

    def test_older_operandi_builds_still_send(self):
        class Older(FakeOperandi):
            put_items = None

            def export_file(self, path, format=None, items=None, local=False,
                            selected=False):
                return FakeOperandi.export_file(self, path, format, items, sync=False)
        host = Older()
        host.add(1, "Body")
        host.add(2, "Head")
        self.assertEqual(bridge.send(host), "Sent 2 meshes to Layout")
        self.assertEqual(sorted(host.exported), [1, 2])
        self.assertEqual(len(host.undo), 2, "one tag per mesh")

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


class ChangesTests(Folders):
    def sent(self, cancel_after=None):
        host = Watching(cancel_after)
        host.add(1, "Body")
        host.add(2, "Head")
        host.add(3, "Hat")
        host.parents[3] = 2
        bridge.send(host)
        self.requests()
        changes = bridge.Changes(host, "lightwave_bridge")
        bridge.update(host, changes=changes)  # learns where it stands
        host.exported.clear()
        host.steps.clear()
        return host, changes

    def test_only_edited_meshes_are_exported(self):
        host, changes = self.sent()
        host.meshes[1]["shape"] = "body with a bevel"
        host.changed(1, "mesh")
        self.assertEqual(bridge.update(host, changes=changes), "Updated 1 mesh in Layout")
        self.assertEqual(host.exported, [1], "the others aren't written again")
        self.assertEqual(bridge.update(host, changes=changes), "Layout is up to date")
        self.assertEqual(host.exported, [1])

    def test_moving_a_parent_rewrites_what_is_under_it(self):
        host, changes = self.sent()
        host.changed(2, "transform")
        bridge.update(host, changes=changes)
        self.assertEqual(sorted(host.exported), [2, 3])

    def test_settings_that_cant_change_the_export_are_ignored(self):
        host, changes = self.sent()
        host.changed(1, "visibility", "keys")
        bridge.update(host, changes=changes)
        self.assertEqual(host.exported, [])

    def test_the_kits_own_edits_are_ignored(self):
        host, changes = self.sent()
        host.changed(1, "channels", cause="kit:lightwave_bridge")
        bridge.update(host, changes=changes)
        self.assertEqual(host.exported, [])

    def test_a_material_change_rewrites_every_sent_mesh(self):
        host, changes = self.sent()
        host.tell("material_changed", materials=["Red"], layers=[])
        bridge.update(host, changes=changes)
        self.assertEqual(sorted(host.exported), [1, 2, 3])

    def test_missed_events_or_a_new_scene_mean_writing_everything(self):
        for kind in ("resync", "scene_loaded"):
            host, changes = self.sent()
            host.tell("scene_loaded" if kind == "scene_loaded" else "item_changed",
                      **({} if kind == "scene_loaded" else {"items": []}))
            if kind == "resync":
                host.handlers["item_changed"]({"kind": "resync", "cause": "edit"})
            bridge.update(host, changes=changes)
            self.assertEqual(sorted(host.exported), [1, 2, 3], kind)

    def test_without_events_every_mesh_is_compared(self):
        host = FakeOperandi()
        host.add(1, "Body")
        bridge.send(host)
        self.requests()
        changes = bridge.Changes(host)
        host.exported.clear()
        self.assertEqual(bridge.update(host, changes=changes), "Layout is up to date")
        self.assertEqual(bridge.update(host, changes=changes), "Layout is up to date")
        self.assertEqual(host.exported, [1, 1])


class ProgressTests(Folders):
    def test_the_window_names_each_mesh_as_it_is_written(self):
        host = Watching()
        host.add(1, "Body")
        host.add(2, "Head")
        bridge.send(host)
        self.assertEqual(host.steps, ["Writing Body (1 of 2)", "Writing Head (2 of 2)"])

    def test_cancel_stops_before_the_next_mesh_and_sends_what_was_written(self):
        host = Watching(cancel_after=1)
        host.add(1, "Body")
        host.add(2, "Head")
        self.assertEqual(bridge.send(host), "Cancelled: sent 1 of 2 meshes to Layout")
        self.assertEqual(host.exported, [1])
        [req] = self.requests()
        self.assertEqual([Path(o).name for o in req["objects"]], ["Body.lwo"])

    def test_a_cancelled_update_keeps_the_rest_for_later(self):
        host = Watching()
        host.add(1, "Body")
        host.add(2, "Head")
        bridge.send(host)
        self.requests()
        changes = bridge.Changes(host)
        bridge.update(host, changes=changes)
        host.exported.clear()
        host.steps.clear()
        host.cancel_after = 1
        for id in (1, 2):
            host.meshes[id]["shape"] = "edited"
            host.changed(id, "mesh")
        bridge.update(host, changes=changes)
        self.assertEqual(host.exported, [1])
        host.cancel_after = None
        self.requests()
        bridge.update(host, changes=changes)
        self.assertEqual(host.exported, [1, 2])


class LayoutStageTests(Folders):
    def obj(self, size):
        path = Path(self.temp.name) / "Bike.lwo"
        path.write_bytes(b"x" * size)
        return str(path)

    def test_waiting_then_loading_then_answered(self):
        name = messages.request("update", [self.obj(2500000)])
        sent = messages.sent[name]["time"]
        self.assertEqual(messages.stage(sent + 1), "Waiting for Layout to take Bike (2.5 MB)")
        (messages.root() / "inbox" / (name + ".json")).unlink()  # Layout took it
        self.assertEqual(messages.stage(sent + 42),
                         "Layout is loading Bike (2.5 MB): 42 s so far "
                         "(Layout doesn't report how far along it is)")
        self.assertTrue(messages.busy())
        self.assertFalse(messages.not_running(sent + 600), "a long load isn't an alarm")
        messages._write(messages.root() / "outbox", name, {"ok": True, "message": "Layout: updated 1"})
        [reply] = messages.replies()
        self.assertIn("seconds", reply)
        self.assertFalse(messages.busy())
        self.assertIsNone(messages.stage())

    def test_untaken_for_five_seconds_means_layout_isnt_listening(self):
        name = messages.request("add", [self.obj(10)])
        sent = messages.sent[name]["time"]
        self.assertFalse(messages.not_running(sent + 4))
        self.assertTrue(messages.not_running(sent + 6))

    def test_a_queued_request_behind_a_long_load_is_no_alarm(self):
        first = messages.request("update", [self.obj(10)])
        messages.request("update", [self.obj(10)])
        (messages.root() / "inbox" / (first + ".json")).unlink()
        self.assertFalse(messages.not_running(messages.sent[first]["time"] + 600))

    def test_sizes_read_well(self):
        self.assertEqual(messages.size_text(512), "512 bytes")
        self.assertEqual(messages.size_text(1234567890), "1.2 GB")

    def test_auto_update_waits_while_layout_is_still_loading(self):
        host = FakeOperandi()
        host.add(1, "Body")
        bridge.send(host)  # not answered yet
        auto = bridge.AutoUpdate(host)
        host.meshes[1]["shape"] = "edited while Layout loads"
        host.edit()
        auto.tick()
        self.assertIsNone(auto.tick(), "Layout is busy")
        self.requests()  # Layout answers
        self.assertEqual(auto.tick(), "Updated 1 mesh in Layout")

    def test_the_reply_says_how_long_a_slow_load_took(self):
        import lightwave_bridge
        self.assertEqual(lightwave_bridge._answer({"message": "Layout: updated 1", "seconds": 47.6}),
                         "Layout: updated 1 (took 48 s)")
        self.assertEqual(lightwave_bridge._answer({"message": "Layout: updated 1", "seconds": 0.4}),
                         "Layout: updated 1")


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
