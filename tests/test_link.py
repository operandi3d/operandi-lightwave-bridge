"""The LWO Link actions against a stand-in for Operandi.

The stand-in keeps meshes and tags in memory and writes and reads a
plain one-surface LWO3 (points, quads, an optional weight map), enough to
run create, import, status, send, receive, reconnect, owners and detach
end to end on real files.

Run from the repository root: python3 -B -m unittest discover -s tests
"""
import contextlib
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "kits", "lwo_link", "python"))

from lwo_link import layers, lwo3, materials, sync  # noqa: E402
from lwo_link import object_link as link  # noqa: E402
from lwo_link.lwo3 import LinkError  # noqa: E402


def chunk(id, body):
    out = id + struct.pack(">I", len(body)) + body
    return out + (b"\0" if len(body) % 2 else b"")


def string(text):
    data = text + b"\0"
    return data + (b"\0" if len(data) % 2 else b"")


def write_lwo3(meshes, pivots=None):
    """meshes: [{"points", "polygons", "weights"}]; pivots per layer."""
    body = chunk(b"TAGS", string(b"Default"))
    for n, mesh in enumerate(meshes):
        pivot = pivots[n] if pivots else (0, 0, 0)
        body += chunk(b"LAYR", struct.pack(">HH3f", n, 0, *pivot) + string(b"Layer"))
        pts = [tuple(a + b for a, b in zip(p, pivot)) for p in mesh["points"]]
        body += chunk(b"PNTS", b"".join(struct.pack(">3f", *p) for p in pts))
        for name, values in sorted((mesh.get("weights") or {}).items()):
            body += chunk(b"VMAP", b"WGHT" + struct.pack(">H", 1) + string(name.encode())
                          + b"".join(struct.pack(">Hf", i, v) for i, v in sorted(values.items())))
        faces = b"".join(struct.pack(">H", len(f)) + struct.pack(">%dH" % len(f), *f)
                         for f in mesh["polygons"])
        body += chunk(b"POLS", b"FACE" + faces)
        body += chunk(b"PTAG", b"SURF" + b"".join(struct.pack(">HH", i, 0)
                                                    for i in range(len(mesh["polygons"]))))
    return lwo3.form(b"LWO3", body)


def read_lwo3(data):
    """The layers as meshes, points relative to each layer's pivot."""
    out = []
    pivot = None
    for c in lwo3.read(data[12:]):
        r = lwo3.Reader(c.data)
        if c.id == b"LAYR":
            r.word(), r.word()
            pivot = struct.unpack(">3f", r.take(12))
            out.append({"points": [], "polygons": [], "weights": {}, "materials": []})
        elif c.id == b"PNTS":
            for i in range(0, len(c.data), 12):
                p = struct.unpack(">3f", c.data[i:i + 12])
                out[-1]["points"].append(tuple(a - b for a, b in zip(p, pivot)))
        elif c.id == b"VMAP" and c.data[:4] == b"WGHT":
            r.take(6)
            name = r.string().decode()
            out[-1]["weights"][name] = {}
            while not r.empty():
                i = r.vx()
                out[-1]["weights"][name][i] = struct.unpack(">f", r.take(4))[0]
        elif c.id == b"POLS":
            r.take(4)
            while not r.empty():
                n = r.word()
                out[-1]["polygons"].append([r.vx() for _ in range(n)])
                out[-1]["materials"].append("Default")
    return out


class Host(object):
    """Just enough of the operandi module for the link."""

    def __init__(self):
        self.meshes = {}
        self.tags = {}
        self.selected = []
        self.next = 1

    def scene_snapshot(self, matrices):
        return {"meshes": self.items(), "scatters": []}

    def add(self, mesh):
        id = self.next
        self.next += 1
        self.meshes[id] = {"points": list(mesh["points"]), "polygons": mesh["polygons"],
                           "weights": dict(mesh.get("weights") or {}),
                           "materials": ["Default"] * len(mesh["polygons"])}
        self.tags[id] = {}
        return id

    def items(self):
        return [{"id": id, "kind": "mesh", "selected": id in self.selected,
                 "tags": dict(self.tags[id])} for id in sorted(self.meshes)]

    def set_tag(self, item, kind, value):
        if value:
            self.tags[item][kind] = value
        else:
            self.tags[item].pop(kind, None)

    def put_items(self, entries, label):
        ids = [entry["item"] for entry in entries]
        if any(item not in self.tags for item in ids):
            raise LinkError("Missing item")
        for entry in entries:
            self.tags[entry["item"]].update(entry["tags"])
        return ids

    def mesh_get(self, item, data=False):
        m = self.meshes[item]
        out = {"item": item, "points": m["points"], "polygons": m["polygons"]}
        if data:
            out.update(weights=m["weights"], uvs={}, morphs={}, materials=m["materials"])
        return out

    def mesh_set(self, points, polygons=None, item=None, weights=None, uvs=None, morphs=None):
        m = self.meshes[item]
        assert len(points) == len(m["points"])
        m["points"] = [tuple(p) for p in points]
        if weights is not None:
            m["weights"] = weights

    def export_file(self, path, format=None, items=None, local=False):
        assert format == "lwo3" and local
        with open(path, "wb") as f:
            f.write(write_lwo3([self.meshes[i] for i in items]))
        return []

    def undo_group(self, name):
        return contextlib.nullcontext()

    def history(self):
        return {"mark": 0, "undo": [], "redo": []}

    def material_get(self, tag):
        raise LinkError("No Material Group for the material %r" % tag)

    def file_meshes(self, path):
        with open(path, "rb") as f:
            return {"meshes": read_lwo3(f.read()), "notes": []}

    def import_file(self, path):
        return [self.add(m) for m in self.file_meshes(path)["meshes"]]


QUAD = {"points": [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], "polygons": [[0, 1, 2, 3]],
        "weights": {"Weight": {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.0}}}


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.host = Host()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)

    def created(self):
        id = self.host.add(QUAD)
        self.host.selected = [id]
        link.run(self.host, "create", self.path("Thing.lwo"))
        return id

    def record(self, id):
        return json.loads(self.host.tags[id][link.TAG])

    def test_create_writes_the_object_and_tags_the_mesh(self):
        id = self.created()
        self.assertTrue(os.path.isfile(self.path("Thing.lwo")))
        self.assertEqual(self.record(id)["ids"], [id])
        self.assertIn("up to date", link.run(self.host, "status", ""))

    def test_create_refuses_an_existing_file(self):
        open(self.path("Thing.lwo"), "wb").close()
        id = self.host.add(QUAD)
        self.host.selected = [id]
        with self.assertRaises(LinkError):
            link.run(self.host, "create", self.path("Thing.lwo"))
        self.assertEqual(self.host.tags[id], {})

    def test_send_writes_a_new_revision_and_keeps_the_original(self):
        id = self.created()
        before = open(self.path("Thing.lwo"), "rb").read()
        self.host.meshes[id]["points"][1] = (2, 0, 0)
        self.assertIn("geometry (Operandi)", link.run(self.host, "status", ""))
        message = link.run(self.host, "send", "", channels="geometry")
        self.assertTrue(message.startswith("Sent geometry."))
        self.assertEqual(open(self.path("Thing.lwo"), "rb").read(), before)
        new = self.record(id)["object"]
        self.assertRegex(os.path.basename(new), r"^Thing-op-[0-9a-f]{32}\.lwo$")
        self.assertEqual(read_lwo3(open(new, "rb").read())[0]["points"][1], (2, 0, 0))
        self.assertIn("up to date", link.run(self.host, "status", ""))

    def test_receive_takes_only_the_chosen_channel(self):
        id = self.created()
        moved = dict(QUAD, points=[(0, 0, 0), (3, 0, 0), (1, 1, 0), (0, 1, 0)],
                     weights={"Weight": {0: 1.0, 1: 1.0, 2: 1.0, 3: 1.0}})
        with open(self.path("Thing.lwo"), "wb") as f:
            f.write(write_lwo3([moved]))
        message = link.run(self.host, "receive", "", channels="weights")
        self.assertTrue(message.startswith("Received weights."))
        self.assertEqual(self.host.meshes[id]["weights"]["Weight"][2], 1.0)
        self.assertEqual(self.host.meshes[id]["points"][1], (1, 0, 0))
        self.assertIn("geometry (Layout)", link.run(self.host, "status", ""))

    def test_both_sides_edited_is_refused_without_replace(self):
        id = self.created()
        with open(self.path("Thing.lwo"), "wb") as f:
            f.write(write_lwo3([dict(QUAD, points=[(0, 0, 0), (3, 0, 0), (1, 1, 0), (0, 1, 0)])]))
        self.host.meshes[id]["points"][2] = (5, 5, 0)
        with self.assertRaises(LinkError):
            link.run(self.host, "send", "", channels="geometry")
        link.run(self.host, "send", "", channels="geometry", replace=True)

    def test_import_keeps_the_layer_pivot(self):
        pivot = (0.5, 2.0, -1.0)
        with open(self.path("Thing.lwo"), "wb") as f:
            f.write(write_lwo3([QUAD], pivots=[pivot]))
        link.run(self.host, "import", self.path("Thing.lwo"))
        id = max(self.host.meshes)
        self.assertEqual(self.record(id)["pivots"], [struct.pack(">3f", *pivot).hex()])
        self.host.selected = [id]
        self.host.meshes[id]["points"][1] = (2, 0, 0)
        link.run(self.host, "send", "", channels="geometry")
        new = read_lwo3(open(self.record(id)["object"], "rb").read())[0]
        self.assertEqual(new["points"][1], (2, 0, 0))

    def test_reconnect_needs_a_matching_copy(self):
        id = self.created()
        shutil.copy(self.path("Thing.lwo"), self.path("Copy.lwo"))
        self.assertIn("Reconnected", link.run(self.host, "reconnect", self.path("Copy.lwo")))
        self.assertEqual(self.record(id)["object"], self.path("Copy.lwo"))
        with open(self.path("Other.lwo"), "wb") as f:
            f.write(write_lwo3([dict(QUAD, points=[(0, 0, 0), (3, 0, 0), (1, 1, 0), (0, 1, 0)])]))
        with self.assertRaises(LinkError):
            link.run(self.host, "reconnect", self.path("Other.lwo"))

    def test_an_owned_channel_refuses_the_other_side(self):
        id = self.created()
        link.run(self.host, "ownLayout", channels="geometry")
        self.assertIn("geometry — Layout", link.run(self.host, "owners"))
        self.host.meshes[id]["points"][1] = (2, 0, 0)
        with self.assertRaisesRegex(LinkError, "outside its owner"):
            link.run(self.host, "send", "", channels="geometry")

    def test_detach_removes_the_tag_and_keeps_files(self):
        id = self.created()
        self.assertEqual(link.run(self.host, "detach"), "Detached. Files kept")
        self.assertNotIn(link.TAG, self.host.tags[id])
        self.assertTrue(os.path.isfile(self.path("Thing.lwo")))


def material(name, color, archive=True, texture=None):
    """A material in the shape operandi.material_get gives."""
    group = {"id": 5, "parent": None, "name": name,
             "layer": {"blend": "Normal", "enable": True, "invert": False, "opacity": 1.0},
             "kind": {"Group": {"tag": {"Name": name}, "tag_type": "Material"}},
             "extras": {"tags": [{"kind": "LWO3.SURF.v1.0", "value": "AAAA" + color}]} if archive else {}}
    mat = {"id": 6, "parent": 5, "name": name + " Material",
           "layer": {"blend": "Normal", "enable": True, "invert": False, "opacity": 1.0},
           "kind": {"Material": dict({k: 0.0 for k in materials.BASIC + materials.IMPORTED},
                                     diffuse_color=[float(color == "red"), 0.0, 0.0],
                                     shading_model="Principled", double_sided=True,
                                     openpbr={"subsurface_albedo": [0.8] * 3,
                                              "subsurface_uses_diffuse": False}),
                    }}
    return {"group": group, "layers": [mat], "images": {}, "locators": {}}


class SyncDecisionTests(unittest.TestCase):
    CHANGES = {"geometry": "edited:operandi", "materials": "edited:layout", "uv": "both"}

    def test_each_channel_comes_from_the_side_that_edited_it(self):
        self.assertEqual(sync.decisions(self.CHANGES, "geometry", "materials", False),
                         {"geometry": "operandi", "materials": "layout"})
        with self.assertRaisesRegex(LinkError, "side that edited materials"):
            sync.decisions(self.CHANGES, "materials", "", False)

    def test_a_conflict_needs_resolve(self):
        with self.assertRaisesRegex(LinkError, "Resolve the uv conflict"):
            sync.decisions(self.CHANGES, "uv", "", False)
        self.assertEqual(sync.decisions(self.CHANGES, "", "uv", True), {"uv": "layout"})
        with self.assertRaisesRegex(LinkError, "No selected conflicts"):
            sync.decisions(self.CHANGES, "geometry", "", True)

    def test_unchanged_repeated_and_empty_choices_are_refused(self):
        with self.assertRaisesRegex(LinkError, "weights is unchanged"):
            sync.decisions(self.CHANGES, "weights", "", False)
        with self.assertRaisesRegex(LinkError, "only one source"):
            sync.decisions(self.CHANGES, "uv", "uv", True)
        with self.assertRaisesRegex(LinkError, "at least one"):
            sync.decisions(self.CHANGES, "", " ", False)


class MaterialTests(unittest.TestCase):
    def test_receive_copies_surface_values_and_keeps_native_ones(self):
        old = material("Paint", "grey")
        new = material("Paint", "red")
        new["layers"][0]["kind"]["Material"]["double_sided"] = False
        changes = materials.plan_one("Paint", old, new)
        got = changes["layers"][0]["kind"]["Material"]
        self.assertEqual(got["diffuse_color"], [1.0, 0.0, 0.0])
        self.assertTrue(got["double_sided"])  # a native-only setting stays
        self.assertEqual(changes["layers"][0]["id"], 6)
        self.assertEqual(changes["group"]["extras"]["tags"][0]["value"], "AAAAred")

    def test_a_different_structure_is_refused(self):
        old = material("Paint", "grey")
        new = material("Paint", "red")
        new["layers"].append(dict(new["layers"][0], id=7))
        with self.assertRaisesRegex(LinkError, "different layer structure"):
            materials.plan_one("Paint", old, new)

    def test_an_incoming_surface_needs_its_archive(self):
        with self.assertRaisesRegex(LinkError, "unique material group"):
            materials.plan_one("Paint", material("Paint", "grey"),
                               material("Paint", "red", archive=False))

    def test_approximate_exports_are_recognised(self):
        self.assertFalse(materials.approximate(
            ["Paint: No archived LWO3 surface. Converted to static Principled values. "
             "Original network and unsupported inputs omitted"]))
        self.assertTrue(materials.approximate(
            ["Paint: Cyclic LWO3 network. Converted to static Principled values. "
             "Original network and unsupported inputs omitted"]))


class LayerTests(unittest.TestCase):
    def test_place_moves_points_and_pivot(self):
        data = write_lwo3([QUAD])
        pivot = struct.pack(">3f", 1, 2, 3)
        placed = layers.place(data, [pivot])
        self.assertEqual(layers.pivots(placed), [pivot])
        self.assertEqual(read_lwo3(placed)[0]["points"], [tuple(map(float, p)) for p in QUAD["points"]])
        self.assertEqual(layers.polygon_count(placed), 1)


class SampledRigTests(unittest.TestCase):
    J = [0x40000000, 0x40010000]

    def fixture(self, dir):
        from lwo_link import lwo3
        with open(os.path.join(dir, "Box.lwo"), "wb") as f:
            f.write(b"FORM box")
        text = ("LWSC\n8\nFirstFrame 0\nLastFrame 1\nFramesPerSecond 24\n"
                "LoadObjectLayer 1 10000000 Box.lwo\n")
        for i, parent in enumerate([0x10000000, self.J[0]]):
            text += ("AddBone %08X\nBoneRestLength 0.5\nParentItem %08X\n"
                     "HController 3\n" % (self.J[i], parent))
        text += "EndBones\n"
        data = text.encode()

        def joint(id, parent):
            return {"id": id, "parent": parent, "rest": [0, 0, 0, 0, 0, 0, 0.5],
                    "keys": [[0, 0, 0, 3.1, 0, 0, 1, 1, 1], [0, 0, 0, -3.1, 0, 0, 1, 1, 1]]}
        cap = {"version": 1, "scene_sha256": lwo3.digest(data), "owner": 0x10000000,
               "first": 0, "last": 1, "fps": 24.0,
               "objects": [{"id": 0x10000000, "sha256": lwo3.digest(b"FORM box")}],
               "joints": [joint(self.J[0], 0x10000000), joint(self.J[1], self.J[0])]}
        return data, cap

    def test_a_matching_recording_passes(self):
        from lwo_link import sampled
        with tempfile.TemporaryDirectory() as dir:
            data, cap = self.fixture(dir)
            shot = sampled.Shot(data, dir)
            sampled.validate(sampled.parse_capture(json.dumps(cap).encode(), data), shot)
            # IK on the bones is what the recording replaces; the mesh is free.
            self.assertEqual(shot.driven, set(self.J))

    def test_every_mismatch_is_refused(self):
        from lwo_link import sampled
        from lwo_link.lwo3 import LinkError
        with tempfile.TemporaryDirectory() as dir:
            data, cap = self.fixture(dir)
            shot = sampled.Shot(data, dir)
            for change in (
                lambda c: c["joints"].pop(),                      # a bone missing
                lambda c: c["joints"][1].update(parent=0x10000000),  # wrong parent
                lambda c: c["joints"][0]["rest"].__setitem__(6, 0.6),  # wrong length
                lambda c: c.update(fps=25.0),                     # wrong timing
                lambda c: c["objects"][0].update(sha256="0" * 64),  # other object
                lambda c: c["joints"][0]["keys"][0].__setitem__(6, 0),  # zero scale
            ):
                bad = json.loads(json.dumps(cap))
                change(bad)
                with self.assertRaises(LinkError):
                    sampled.validate(sampled.parse_capture(json.dumps(bad).encode(), data), shot)
            with self.assertRaises(LinkError):
                sampled.parse_capture(json.dumps(cap).encode(), data + b"\n")

    def test_angles_take_the_nearest_turn_and_flip_with_handedness(self):
        from lwo_link import sampled
        axes = sampled.channels([[1, 0, 0], [0, 1, 0], [0, 0, 1]])
        self.assertEqual(axes[2], ("pos.Z", -1))
        self.assertEqual(axes[3], ("rot.Y", -1))
        self.assertEqual(axes[6], ("scl.X", 1.0))
        joint = {"keys": [[0, 0, 0, 3.1, 0, 0, 1, 1, 1], [0, 0, 0, -3.1, 0, 0, 1, 1, 1]]}
        time = {"rate": [24, 1], "ticks_per_second": 2400}
        keys = sampled.curve(joint, 3, -1, 0, time)["keys"]
        self.assertEqual([k["time"] for k in keys], [0, 100])
        self.assertAlmostEqual(keys[1]["value"], 3.1 - 2 * math.pi)


class ShotReviewTests(unittest.TestCase):
    def item(self, joint=False, keys=1):
        curve = {"keys": [{"time": t * 100, "value": float(t)} for t in range(keys)]}
        return {"joint": joint, "channels": {"rot.Y": {"curve": curve, "rest": 0.0}},
                "transform": {"translation": [0.0, 0.0, 0.0], "rotation": [0.0] * 3,
                              "scale": [1.0] * 3},
                "pivot": {"position": [0.0] * 3, "rotation": [0.0] * 3}}

    def test_values_split_into_transforms_rig_and_animation(self):
        from lwo_link import review
        groups, tracks = review.split(self.item())
        self.assertIn("rot.Y", groups["transforms"])
        self.assertEqual(tracks["keyed"], [])
        groups, tracks = review.split(self.item(keys=2))
        self.assertIn("rot.Y", groups["animation"])
        self.assertEqual(groups["transforms"]["@rest"], {"rot.Y": 0.0})
        groups, _ = review.split(self.item(joint=True))
        self.assertIn("pos.X", groups["rig"])
        self.assertNotIn("pos.X", groups["transforms"])

    def test_changes_respect_owners(self):
        from lwo_link import review
        base = {"local": "a", "remote": "b"}
        self.assertEqual(review.change(base, "a", "b", "shared"), "clean")
        self.assertEqual(review.change(base, "x", "b", "shared"), "edited:operandi")
        self.assertEqual(review.change(base, "x", "b", "layout"), "nonOwner:operandi")
        self.assertEqual(review.change(base, "x", "y", "operandi"), "both")

    def test_choices_need_the_editing_side_and_resolve_for_conflicts(self):
        from lwo_link import review
        from lwo_link.lwo3 import LinkError

        class R(object):
            changes = ["edited:layout", "both", "clean"]
        self.assertEqual(review.choices(R, "", "transforms", False), {0: "layout"})
        for send, receive, resolve in (("transforms", "", False), ("", "animation", False),
                                       ("", "rig", False), ("", "transforms", True),
                                       ("", "", False), ("rig", "rig", True)):
            with self.assertRaises(LinkError):
                review.choices(R, send, receive, resolve)
        self.assertEqual(review.choices(R, "rig", "", True), {1: "operandi"})


if __name__ == "__main__":
    unittest.main()
