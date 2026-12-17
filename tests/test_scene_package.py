"""Scene and companion object publication with generated layers."""
from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import struct
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
KIT = ROOT.parent / "kits" / "lwo_link" / "python"
sys.path.insert(0, str(KIT))
import lwo_link
from lwo_link import frame_copies, layers, lwo3, new_scene, object_link, shot
from lwo_link.lwo3 import LinkError
from lwo_link.scene_package import prepare_scene


def package(host, target, **options):
    return prepare_scene(host, target, **options).publish(host)


def text_bytes(text):
    s = text.encode() + b"\0"
    return s + b"\0" * (len(s) % 2)


class Host:
    CommandError = RuntimeError

    def __init__(self):
        self.meshes = {
            9: {"points": [], "polygons": []},
            3: {"points": [(0, 0, 0), (2, 0, 0), (1, 1, 0)], "polygons": [[0, 1, 2]]},
            8: {"points": [(0, 0, 0), (0, 1, 0), (2, 0, 1)], "polygons": [[0, 1, 2]]},
        }
        self.names = {9: "Empty", 3: "Body", 8: "Wheel", 14: "Camera"}
        self.tags = {id: {} for id in self.names}
        self.rejected_tag = None
        self.swap_points = False
        self.version = 8
        self.time = 4.25
        self.current_cache_call = None
        self.undo_stack = []
        self.mark = 0
        self.selected = [8]
        self.messages = []

    def panel_set(self, panel, key, value):
        self.messages.append((panel, key, value))

    def scene_snapshot(self, matrices):
        return {"meshes": self.items(), "scatters": []}

    def items(self):
        return [{"id": item, "name": self.names[item], "tags": self.tags[item],
                 "selected": item in self.selected,
                 "kind": "mesh" if item in self.meshes else "camera", "parent": 3 if item == 8 else None}
                for item in self.names]

    def export_file(self, path, format=None, items=None, local=False):
        assert local == (format == "lwo3")
        if local:
            self.exported = items
            data = self.object_bytes(items, b"LWO3")
            Path(path).write_bytes(data)
            return ["LWO3 report"]
        companion = Path(path).with_suffix(".lwo")
        companion.write_bytes(self.object_bytes([id for id in items if id in self.meshes], b"LWO2"))
        first = 2 if 9 in items else 1
        output = [f"LWSC\n{self.version}\nFirstFrame 3\nLastFrame 5\nFramesPerSecond 24",
                  "AddNullObject 10000000 Empty",
                  f"LoadObjectLayer {first} 10000001 {companion}",
                  f"LoadObjectLayer {first+1} 10000002 {companion}",
                  "ObjectMotion\nNumChannels 9\nChannel 0\n{ Envelope\n  1\n  Key 4 0.125 3 0 0 0 0 0 0\n  Behaviors 1 1\n}",
                  "ParentItem 10000001\nAddCamera 30000000"]
        path.write_bytes(("\n".join(output) + "\n").encode())
        return [f"Objects written to {companion}", "LWS report"]

    def object_bytes(self, items, format):
        body = b""
        for number, item in enumerate(items):
            data = self.meshes[item]
            body += layers.chunk(b"LAYR", struct.pack(">HHfff", number, 0, 0, 0, 0) + text_bytes(self.names[item]))
            points = self.meshes[8]["points"] if self.swap_points and format == b"LWO3" and item == 3 else data["points"]
            body += layers.chunk(b"PNTS", b"".join(struct.pack(">fff", *p) for p in points))
            for poly in data["polygons"]:
                body += layers.chunk(b"POLS", b"FACE" + struct.pack(">4H", len(poly), *poly))
        return lwo3.form(format, body)

    def mesh_get(self, item, data=False):
        return self.meshes[item]

    def file_meshes(self, path):
        return {"meshes": [self.meshes[id] for id in self.exported]}

    def anim_get(self, item):
        return {"time": {"rate": [24, 1], "ticks_per_second": 2400,
                         "start": 300, "current": round(100*self.time)}}

    def query(self, command, item):
        assert command == "operandi.anim.query"
        return dict(pending=[], playing=None, job=None, frame=self.time, keyTime=self.time,
                    seconds=self.time/24, snap=False)

    def set_time(self, frame):
        self.time = frame

    def run(self, command, **args):
        if command == "operandi.time.set":
            self.time = args["time"] * 24
            return
        assert command == "operandi.mdd.export"
        self.current_cache_call = (self.time, args)
        assert args["space"] == "layout-object"
        assert (args["first"], args["last"]) == (3, 5)
        pts = self.meshes[args["item"]]["points"]
        frames = []
        for f in range(args["first"], args["last"] + 1):
            frames.append(b"".join(struct.pack(">fff", x, y, z + (f-3)*.1) for x,y,z in pts))
        Path(args["filename"]).write_bytes(
            struct.pack(">IIfff",len(frames),len(pts),3/24,4/24,5/24) + b"".join(frames))

    def set_tag(self, item, key, value):
        if self.rejected_tag == item:
            raise LinkError("interrupted test")
        self.tags[item][key] = value

    @contextmanager
    def undo_group(self, name):
        saved = {id: dict(tags) for id, tags in self.tags.items()}
        try:
            yield
        finally:
            if saved != self.tags:
                self.mark += 1
                self.undo_stack.append((self.mark, saved))

    def history(self):
        return {"mark": self.mark, "undo": [{"mark": m} for m, _ in self.undo_stack]}

    def undo(self, steps):
        for _ in range(steps):
            _, self.tags = self.undo_stack.pop()


class PackageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="scene-package-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.scene = self.root / "New scene.lws"
        self.host = Host()
        self.addCleanup(new_scene.cancel)

    def test_refuse_empty_or_unsafe_selection(self):
        for selection in ([], [14]):
            self.host.selected = selection
            with self.assertRaisesRegex(LinkError, "Select at least one"):
                new_scene.run(self.host, "sceneCheck", str(self.scene), "0")
        with self.assertRaisesRegex(LinkError, "circular"):
            new_scene._selected([dict(id=9, kind="mesh", parent=9, selected=True)], "Frozen shape")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_instanced_parent_and_many_copies_refuse_before_export(self):
        self.host.scene_snapshot = lambda matrices: {
            "meshes": [dict(id=3, instance_of=99, name="Body")], "scatters": []}
        with self.assertRaisesRegex(LinkError, "Body is an instance"):
            new_scene.run(self.host, "sceneCheck", str(self.scene), "0")
        self.host.scene_snapshot = lambda matrices: {
            "meshes": [], "scatters": [dict(replicator=8, count=4000)]}
        with self.assertRaisesRegex(LinkError, "4,000 instanced copies"):
            new_scene.run(self.host, "sceneCheck", str(self.scene), "1")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_baking_includes_mesh_parents_and_respects_camera_selection(self):
        items = self.host.items() + [dict(id=15, name="B", kind="camera", parent=None)]
        self.assertEqual(new_scene._selected(items, "Baked motion")[0], [3, 8, 14, 15])
        items[-1]["selected"] = True
        self.assertEqual(new_scene._selected(items, "Baked motion")[0], [3, 8, 15])
        report = new_scene.run(self.host, "sceneCheck", str(self.scene), "3")
        self.assertIn("Camera — Camera", report)
        self.assertIn("2 point cache", report)
        new_scene.run(self.host, "sceneWrite", str(self.scene), "3")
        self.assertEqual(len(list(self.root.glob("*.mdd"))), 2)
        self.assertEqual(self.host.time, 4.25)
        self.assertEqual(self.host.tags[8], {})

    @unittest.skipIf(sys.version_info < (3, 11), "Panel manifest needs tomllib")
    def test_panel_review_cancel_changes_and_publish(self):
        import tomllib
        panels = tomllib.loads((KIT.parent / "kit.toml").read_text(encoding="utf8"))["panel"]
        panel = next(p for p in panels if p["id"] == "newScene")
        choices = next(field for field in panel["field"] if field["key"] == "mode")
        self.assertEqual(tuple(choices["choices"]), new_scene.MODES)
        buttons = {b["label"]: b["command"].split() for b in panel["button"]}

        def press(label):
            command, arg = buttons[label]
            self.assertEqual(command, "lwo_link.link")
            lwo_link.link(action=arg.split(":")[1], shot=str(self.scene), mode="0")
            dest, key, status = self.host.messages[-1]
            self.assertEqual((dest, key), ("lwo_link.newScene", "status"))
            return status

        with patch.dict(sys.modules, {"operandi": self.host}), patch("builtins.print"):
            self.assertIn("Body", press("Check New Scene"))
            press("Cancel Scene Check")
            with self.assertRaisesRegex(LinkError, "Check the new scene again"):
                press("Write New Scene")
            press("Check New Scene")
            self.host.selected = [3, 8]
            with self.assertRaisesRegex(LinkError, "Check the new scene again"):
                press("Write New Scene")
            press("Check New Scene")
            self.host.meshes[8]["points"][0] = (5, 5, 5)
            with self.assertRaisesRegex(LinkError, "Check the new scene again"):
                press("Write New Scene")
            self.assertEqual(list(self.root.iterdir()), [])
            self.assertEqual(self.host.mark, 0)
            press("Check New Scene")
            self.assertIn("Open this new shot", press("Write New Scene"))
            self.assertTrue(self.scene.is_file())
            self.assertEqual(self.host.mark, 1)

    def test_uses_opposite_layer_order_and_keeps_ids_parent_and_motion(self):
        result = package(self.host, self.scene, mesh_ids=[8, 3])
        self.assertEqual(result["notes"], ["LWS report", "LWO3 report"])
        companion = self.scene.with_suffix(".lwo")
        self.assertEqual(companion.read_bytes()[8:12], b"LWO3")
        expected = ["10000001:2", "10000002:1"]
        data = self.scene.read_bytes()
        self.assertEqual(shot.targets(data, companion, self.root), expected)
        self.assertIn(b"ParentItem 10000001\nAddCamera 30000000", data)
        self.assertIn(b"Key 4 0.125 3", data)
        record = object_link.Link.from_json(self.host.tags[8][object_link.TAG])
        self.assertEqual(record.ids, [8, 3])
        self.assertEqual(record.targets, expected)
        self.assertEqual(self.host.tags[3], self.host.tags[8])
        self.assertEqual(self.host.tags[9], {})
        self.host.undo(1)
        self.assertEqual(self.host.tags[3], {})
        self.assertTrue(self.scene.exists())

    def test_wrong_layers_refuse_before_files_or_tags(self):
        self.host.swap_points = True
        with self.assertRaisesRegex(LinkError, "different names, points or ordered polygons"):
            package(self.host, self.scene, mesh_ids=[8, 3])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.host.history()["mark"], 0)

    def test_missing_parent_refuses(self):
        with self.assertRaisesRegex(LinkError, "Include the parent"):
            package(self.host, self.scene, scene_items=[8])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_single_frame_scenes_have_the_right_objects_and_no_reader(self):
        report = new_scene.run(self.host, "sceneCheck", str(self.scene), "4")
        self.assertIn("3 numbered LWS and LWO3 pairs", report)
        self.assertEqual(list(self.root.iterdir()), [])
        new_scene.run(self.host, "sceneWrite", str(self.scene), "4")
        self.assertEqual(len(list(self.root.iterdir())), 6)
        for f in range(3, 6):
            name = self.root / f"New scene-{f:04d}.lws"
            model = name.with_suffix(".lwo")
            data = name.read_bytes()
            self.assertIn(f"FirstFrame {f}\nLastFrame {f}\n".encode(), data)
            self.assertIn(b"ParentItem 10000001", data)
            self.assertNotIn(b"MD_Plug", data)
            self.assertEqual(shot.targets(data, model, self.root), ["10000001:1", "10000002:2"])
            points = [c.data for c in lwo3.read(model.read_bytes()[12:]) if c.id == b"PNTS"]
            self.assertEqual(len(points), 2)
            for layer in points:
                self.assertAlmostEqual(struct.unpack_from(">fff", layer)[2], .1 * (f-3))
        self.assertEqual(self.host.mark, 0)

    def test_frame_collision_or_excessive_output_writes_nothing(self):
        target = self.root / "New scene-0005.lws"
        new_scene.run(self.host, "sceneCheck", str(self.scene), "4")
        target.write_bytes(b"existing")
        with self.assertRaisesRegex(LinkError, "exists"):
            new_scene.run(self.host, "sceneWrite", str(self.scene), "4")
        with patch.object(frame_copies, "MAX_BYTES", 1), self.assertRaisesRegex(LinkError, "256 MiB"):
            new_scene.run(self.host, "sceneCheck", str(self.scene), "4")
        self.assertEqual(list(self.root.iterdir()), [target])
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertEqual(self.host.time, 4.25)

    def test_frame_bounds_and_invalid_coordinates(self):
        points = struct.pack(">6f", -1, 3, 8, 5, -6, 2)
        cache = struct.pack(">IIf", 1, 2, 0.) + points
        chunks = lwo3.read(layers.chunk(b"LAYR", bytes(18)) + layers.chunk(b"PNTS", bytes(24))
                           + layers.chunk(b"BBOX", bytes(24)) + layers.chunk(b"TAGS", b"Body\0"))
        result = frame_copies.model_at(chunks, {1: cache}, 0)
        self.assertEqual(lwo3.read(result[12:])[-1].raw, chunks[-1].raw)
        self.assertEqual(struct.unpack(">6f", lwo3.read(result[12:])[2].data), (-1, -6, 2, 5, 3, 8))
        with self.assertRaisesRegex(LinkError, "invalid point"):
            frame_copies.model_at(chunks, {1: cache[:-4] + struct.pack(">f", float("nan"))}, 0)

    def test_last_frame_publish_failure_cleans_up_entire_set(self):
        original = os.link

        def interrupted(source, destination):
            if destination.endswith("-0005.lws"):
                raise OSError("disk full")
            original(source, destination)

        new_scene.run(self.host, "sceneCheck", str(self.scene), "4")
        with patch("os.link", interrupted), self.assertRaisesRegex(LinkError, "disk full"):
            new_scene.run(self.host, "sceneWrite", str(self.scene), "4")
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.host.mark, 0)

    def test_existing_destination_refuses_before_any_output(self):
        companion = self.scene.with_suffix(".lwo")
        companion.write_bytes(b"preexisting")
        with self.assertRaisesRegex(LinkError, "Choose a new scene and object"):
            package(self.host, self.scene, mesh_ids=[8, 3])
        self.assertEqual(companion.read_bytes(), b"preexisting")
        self.assertFalse(self.scene.exists())

    def test_old_writer_refuses(self):
        self.host.version = 3
        with self.assertRaisesRegex(LinkError, "writes LWSC 8"):
            package(self.host, self.scene, mesh_ids=[8, 3])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_second_tag_rolls_back_first_and_files(self):
        self.host.rejected_tag = 3
        with self.assertRaisesRegex(LinkError, "interrupted test"):
            package(self.host, self.scene, mesh_ids=[8, 3])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.host.tags[8], {})

    def test_render_package_bakes_native_cache_at_first_frame_and_restores_time(self):
        self.host.time = 4.2
        result = package(self.host, self.scene, mesh_ids=[8, 3], cache_ids=[8], link=False)
        before_bake, bake_args = self.host.current_cache_call
        self.assertEqual(before_bake, 3)
        self.assertEqual(bake_args["item"], 8)
        self.assertAlmostEqual(self.host.time, 4.2)
        manifest = json.loads(self.scene.with_suffix(".json").read_text())
        self.assertEqual((manifest["first"], manifest["last"], manifest["fps"]), (3, 5, 24))
        self.assertEqual(manifest["caches"], result["caches"])
        cache = manifest["caches"][0]
        self.assertEqual(cache["layout_item"], "10000002:1")
        self.assertEqual(cache["bytes"], 8 + 4*3 + 12*3*3)
        self.assertEqual((self.root / cache["file"]).stat().st_size, cache["bytes"])
        self.assertEqual(self.host.tags[8], {})

    def test_cache_disagreement_restores_time_and_refuses_all_files(self):
        self.host.time = 4.2
        run = self.host.run
        def wrong_cache(command, **args):
            run(command, **args)
            if command == "operandi.mdd.export":
                p = Path(args["filename"])
                data = bytearray(p.read_bytes())
                struct.pack_into(">f", data, 20, 2.0)
                p.write_bytes(data)
        self.host.run = wrong_cache
        with self.assertRaisesRegex(LinkError, "first cache sample differs"):
            package(self.host, self.scene, mesh_ids=[8, 3], cache_ids=[8], link=False)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertAlmostEqual(self.host.time, 4.2)


if __name__ == "__main__":
    unittest.main()
