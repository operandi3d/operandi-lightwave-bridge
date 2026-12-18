"""Offline Update Layout model preparation with generated files."""
import copy
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from host_recipe import HOST, run_recipe
from test_link import Host, LinkError, chunk, link, lwo3, read_lwo3, string, write_lwo3
from test_revisions import PLAIN, SPLIT
from lwo_link import open_model, shot, sync


class ModelHost(Host):
    def __init__(self):
        super().__init__()
        self.anim = {"pending": [], "playing": None, "job": None}

    def query(self, command, item):
        assert command == "operandi.anim.query"
        return self.anim

    def anim_get(self, item):
        return {"rig": []}

    def export_file(self, path, format=None, items=None, local=False):
        super().export_file(path, format, items, local)
        mesh = self.meshes[items[0]]
        data = Path(path).read_bytes()[12:]
        if "polygon_type" in mesh:
            data = b"".join(chunk(c.id, mesh["polygon_type"] + c.data[4:])
                            if c.id == b"POLS" else c.raw for c in lwo3.read(data))
        if "uv" in mesh:
            data += chunk(b"VMAD", b"TXUV\0\2" + string(b"UV")
                          + struct.pack(">HHff", 0, 0, mesh["uv"], 0.5))
        if "smoothing" in mesh:
            data += lwo3.form(b"SURF", chunk(b"    ", string(b"Default") + string(b""))
                              + chunk(b"SMAN", struct.pack(">f", mesh["smoothing"])))
        tags = mesh.get("tags")
        if tags:
            names, indices = tags
            chunks = lwo3.read(data)
            data = chunk(b"TAGS", b"".join(string(name) for name in names))
            for c in chunks:
                if c.id == b"PTAG":
                    data += chunk(b"PTAG", b"SURF" + b"".join(
                        struct.pack(">HH", face, tag) for face, tag in enumerate(indices)))
                elif c.id != b"TAGS":
                    data += c.raw
        Path(path).write_bytes(lwo3.form(b"LWO3", data))


class OpenModelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.host = ModelHost()
        self.item = self.host.add(copy.deepcopy(PLAIN))
        self.host.selected = [self.item]
        self.mesh = self.host.meshes[self.item]
        self.path = self.folder / "Model.lwo"
        self.shot = self.folder / "Shot.lws"
        self.scene = b"LWSC\n8\nLoadObjectLayer 1 10000000 Model.lwo\nObjectMotion\n"
        self.shot.write_bytes(self.scene)

    def create(self):
        link.run(self.host, "create", file=str(self.path))
        link.run(self.host, "reconnect", shot_path=str(self.shot))

    def record(self):
        return link.Link.from_json(self.host.tags[self.item][link.TAG])

    def snapshot(self):
        return (copy.deepcopy(self.host.tags),
                {file: file.read_bytes() for file in self.folder.iterdir()})

    def prepare(self):
        return open_model.prepare(self.host, [self.item])

    def refuse(self, message):
        before = self.snapshot()
        with self.assertRaisesRegex(LinkError, message):
            self.prepare()
        self.assertEqual(before, self.snapshot())

    def test_point_update_stages_verified_bytes_and_link_only(self):
        self.create()
        self.mesh["points"][1] = (2, 0, 0)
        before = self.snapshot()
        plan = self.prepare()
        self.assertEqual(plan.changed, ("geometry",))
        self.assertFalse(plan.topology)
        self.assertEqual(read_lwo3(plan.data)[0]["points"], self.mesh["points"])
        next_link = plan.next_link(self.folder / "Next.lwo", self.shot)
        self.assertEqual(next_link.revision, plan.record.revision + 1)
        self.assertEqual(next_link.token, plan.record.token)
        self.assertEqual(next_link.ids, plan.record.ids)
        self.assertEqual(next_link.pivots, plan.record.pivots)
        self.assertEqual(next_link.targets, plan.record.targets)
        self.assertEqual(next_link.remote, lwo3.inspect(plan.data))
        self.assertEqual(next_link.state("uv")["revision"], self.record().revision)
        self.assertEqual(next_link.state("geometry")["revision"], next_link.revision)
        self.assertEqual(plan.record.to_json(), self.record().to_json())
        self.assertEqual(plan.scene, self.scene)
        self.assertEqual(plan.inputs[str(self.shot)], lwo3.digest(self.scene))
        self.assertEqual(before, self.snapshot())
        with self.assertRaisesRegex(LinkError, "new Layout object"):
            plan.next_link(self.path, self.shot)

    def test_uniform_subdivision_toggle_is_a_topology_update(self):
        self.create()
        for kind in (b"PTCH", b"SUBD"):
            with self.subTest(kind=kind):
                self.mesh["polygon_type"] = kind
                before = self.snapshot()
                plan = self.prepare()
                self.assertTrue(plan.topology)
                self.assertEqual(plan.changed, ("geometry",))
                self.assertEqual([c.data[:4] for c in lwo3.Object(plan.data).chunks if c.id == b"POLS"], [kind])
                self.assertEqual(before, self.snapshot())

    def test_uv_edit_and_face_split(self):
        self.mesh["uv"] = .25
        self.create()
        self.mesh["uv"] = .75
        plan = self.prepare()
        self.assertEqual(plan.changed, ("uv",))
        self.assertEqual(next(iter(lwo3.Object(plan.data).maps.values())),
                         {(0, 1, 0): struct.pack(">ff", .75, .5)})
        self.mesh.update(copy.deepcopy(SPLIT))
        plan = self.prepare()
        self.assertTrue(plan.topology)
        self.assertEqual(plan.changed, ("geometry", "uv"))
        self.assertEqual(read_lwo3(plan.data)[0]["polygons"], SPLIT["polygons"])

    def test_topology_derived_smoothing_stays_pending_and_does_not_block_uv_edits(self):
        self.mesh["smoothing"] = 0.
        self.create()
        before = self.record()
        self.mesh.update(copy.deepcopy(SPLIT), smoothing=.7)
        plan = self.prepare()
        self.assertTrue(plan.topology)
        self.assertEqual(lwo3.inspect(plan.data)["materials"], before.remote["materials"])
        self.assertNotIn("materials", plan.changed)
        self.assertEqual(plan.next_link(self.folder / "Next.lwo", self.shot).local["materials"],
                         before.local["materials"])

    def test_layout_save_can_normalize_a_uv_map_and_advance_remote_baseline(self):
        self.mesh["uv"] = .25
        self.create()
        self.mesh["uv"] = .75
        plan = self.prepare()
        body = b"".join(c.raw for c in lwo3.read(plan.data[12:]) if c.id != b"VMAD")
        point_map = chunk(b"VMAP", b"TXUV\0\2" + string(b"UV") + struct.pack(">Hff", 0, .75, .5))
        surface = lwo3.form(b"SURF", chunk(b"    ", string(b"Default") + string(b""))
                            + chunk(b"SMAN", struct.pack(">f", .8)))
        published = lwo3.form(b"LWO3", body + point_map + surface)
        path = self.folder / "Updated.lwo"
        revised = self.folder / "Updated.lws"
        record = plan.next_link(path, revised, published=published)
        self.assertEqual(record.remote, lwo3.inspect(published))
        self.assertNotEqual(record.local["uv"], record.remote["uv"])
        self.assertNotEqual(record.local["materials"], record.remote["materials"])
        with self.assertRaisesRegex(LinkError, "changed UVs"):
            plan.next_link(path, revised, published=published.replace(
                struct.pack(">Hff", 0, .75, .5), struct.pack(">Hff", 0, .25, .5)))
        path.write_bytes(published)
        revised.write_bytes(self.scene.replace(b"Model.lwo", b"Updated.lwo"))
        link.save(self.host, record)
        self.mesh["points"][1] = (2, 0, 0)
        following = self.prepare()
        self.assertEqual(following.changed, ("geometry",))
        self.assertEqual(lwo3.inspect(following.data)["uv"], record.remote["uv"])

    def test_other_link_follows_only_a_matching_shot(self):
        self.create()
        sibling = self.host.add(copy.deepcopy(PLAIN))
        self.host.selected = [sibling]
        self.shot.write_bytes(self.scene + b"LoadObjectLayer 1 10000001 Other.lwo\n")
        link.run(self.host, "create", file=str(self.folder / "Other.lwo"))
        link.run(self.host, "reconnect", shot_path=str(self.shot))
        self.host.selected = [self.item]
        self.mesh["points"][1] = (2, 0, 0)
        plan = self.prepare()
        self.assertEqual([record.ids for record in plan.following], [[sibling]])
        self.shot.write_bytes(self.scene)
        self.refuse("does not reference this object")

    def test_surface_assignments_keep_layout_definitions(self):
        self.mesh["polygons"] = [[0, 1, 2], [0, 2, 3]]
        self.mesh["tags"] = ([b"Gold", b"Silver"], [0, 1])
        self.create()
        # Link an originally different Layout shader baseline.
        record = self.record()
        surface = lwo3.form(b"SURF", chunk(b"    ", string(b"Gold") + string(b""))
                            + chunk(b"SMAN", struct.pack(">f", .8)))
        raw = lwo3.form(b"LWO3", self.path.read_bytes()[12:] + surface)
        self.path.write_bytes(raw)
        record.remote = lwo3.inspect(raw)
        link.save(self.host, record)
        self.mesh["tags"][1][:] = [1, 0]
        plan = self.prepare()
        self.assertTrue(plan.topology)
        self.assertEqual(plan.changed, ("geometry",))
        self.assertTrue(plan.data.endswith(surface))
        self.assertEqual(topology_assignments(plan.data), [b"Silver", b"Gold"])

    def publish(self, plan, name, published=None):
        path = self.folder / (name + ".lwo")
        scene = self.folder / (name + ".lws")
        record = plan.next_link(path, scene, published=published)
        path.write_bytes(plan.data if published is None else published)
        scene.write_bytes(shot.stage(plan.scene, plan.record.object, str(path), str(self.folder)))
        link.save(self.host, record)
        return record

    def test_restore_keeps_newer_layout_shading_and_can_resend_current_model(self):
        self.mesh["uv"] = .25
        self.create()
        previous = self.record()
        original = self.path.read_bytes()
        self.mesh.update(copy.deepcopy(SPLIT), uv=.75)
        proposed = self.prepare()
        newer_shading = lwo3.form(b"SURF", chunk(b"    ", string(b"Default") + string(b""))
                                  + chunk(b"SMAN", struct.pack(">f", .8)))
        published = lwo3.form(b"LWO3", proposed.data[12:] + newer_shading)
        current = self.publish(proposed, "Updated", published=published)
        before = self.snapshot()
        plan = open_model.prepare_restore(self.host, [self.item], previous)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(plan.topology)
        self.assertEqual(plan.changed, ("geometry", "uv"))
        self.assertEqual(plan.inputs[str(self.path)], lwo3.digest(original))
        self.assertEqual(plan.data, lwo3.form(b"LWO3", original[12:] + newer_shading))
        reverted = self.publish(plan, "Restored")
        self.assertEqual(reverted.revision, current.revision + 1)
        self.assertEqual(reverted.local, previous.local)
        self.assertEqual(reverted.remote["materials"], current.remote["materials"])
        self.assertEqual(self.mesh["polygons"], SPLIT["polygons"])
        reapplied = self.prepare()
        self.assertEqual(reapplied.data, published)

    def test_restore_refuses_pending_model_edits_and_stale_history(self):
        self.create()
        previous = self.record()
        self.mesh["points"][1] = (2, 0, 0)
        self.publish(self.prepare(), "Updated")

        def refuse(record, reason):
            before = self.snapshot()
            with self.assertRaisesRegex(LinkError, reason):
                open_model.prepare_restore(self.host, [self.item], record)
            self.assertEqual(before, self.snapshot())

        self.mesh["points"][1] = (3, 0, 0)
        refuse(previous, "pending Operandi model edits")
        self.mesh["points"][1] = (2, 0, 0)
        for key, value in (("targets", ["10000001:1"]), ("token", "f" * 32), ("revision", 10)):
            with self.subTest(key=key):
                other = link.Link.from_json(previous.to_json())
                setattr(other, key, value)
                refuse(other, "no longer matches")
        self.path.write_bytes(write_lwo3([dict(PLAIN, points=[
            (0, 0, 0), (4, 0, 0), (1, 1, 0), (0, 1, 0)])]))
        refuse(previous, "previous Layout model has changed")

    def test_refuses_unsupported_selection_and_saved_uses(self):
        self.create()
        with self.assertRaisesRegex(LinkError, "Select one"):
            open_model.prepare(self.host, [])
        extra = self.host.add(copy.deepcopy(PLAIN))
        self.host.selected = [extra]
        self.refuse("original linked mesh")
        self.host.selected = [self.item]
        self.shot.write_bytes(self.scene + b"LoadObjectLayer 1 10000001 Model.lwo\n")
        self.refuse("references changed")
        self.host = ModelHost()
        link.run(self.host, "import", file=str(self.path), shot_path=str(self.shot))
        self.item = max(self.host.meshes)
        self.host.selected = [self.item]
        self.refuse("one use")

    def test_refuses_no_edit_pose_and_pending_animation(self):
        self.create()
        self.refuse("No geometry or UV")
        self.mesh["points"][1] = (2, 0, 0)
        with patch.object(self.host, "file_meshes", return_value={"meshes": [PLAIN]}):
            self.refuse("base mesh")
        self.host.anim["pending"] = ["25:pos.X"]
        self.refuse("pending key edits")

    def test_refuses_layout_owner_sync_and_changed_source(self):
        self.create()
        self.mesh["points"][1] = (2, 0, 0)
        record = self.record()
        with patch.object(sync, "_paired", sync.Paired("test", {}, {"link": record.token}, record)):
            self.refuse("Stop Sync")
        link.run(self.host, "ownLayout", channels="geometry")
        self.refuse("owner")
        link.run(self.host, "shareOwnership", channels="geometry")
        edited = dict(PLAIN, points=[(0, 0, 1)] + PLAIN["points"][1:])
        self.path.write_bytes(write_lwo3([edited]))
        self.refuse("saved Layout object")

    def test_refuses_source_changed_during_export(self):
        self.create()
        self.mesh["points"][1] = (2, 0, 0)
        export_file = self.host.export_file

        def changed(*args, **kwargs):
            export_file(*args, **kwargs)
            self.shot.write_bytes(self.scene + b"CurrentFrame 10\n")

        before = self.record().to_json()
        with patch.object(self.host, "export_file", side_effect=changed):
            with self.assertRaisesRegex(LinkError, "changed during transfer"):
                self.prepare()
        self.assertEqual(self.record().to_json(), before)

    def test_refuses_dependencies_and_material_edits(self):
        self.create()
        self.mesh["points"][1] = (2, 0, 0)
        for line, reason in ((b"AddBone 40000000\n", "skeleton"),
                             (b"PointCache path.mdd\n", "cache"),
                             (b"Plugin MeshModifierHandler 1 Unknown\nEndPlugin\n", "plug-in"),
                             (b"MorphTarget 10000000\n", "morph")):
            with self.subTest(line=line):
                self.shot.write_bytes(self.scene + line)
                self.refuse(reason)
        self.shot.write_bytes(self.scene)
        self.mesh["weights"] = {"Weight": {0: 1.}}
        self.refuse("Weight")
        self.mesh["weights"] = {}
        self.mesh["tags"] = ([b"New"], [0])
        self.refuse("material changes")


def topology_assignments(data):
    obj = lwo3.Object(data)
    return [obj.tags[tag] for _, tag in sorted(obj.layers[0].tags.items())]


class NativeOpenModelTests(unittest.TestCase):
    @unittest.skipUnless(HOST, "Set OPERANDI_MCP for the native recipe")
    def test_prepare_through_the_real_editor(self):
        run_recipe(self, """
from lwo_link import open_model
item = op.create_item("mesh", name="Prop")
op.select_items([item])
path = root / "Prop.lwo"
shot = root / "Prop.lws"
shot.write_bytes(b"LWSC\\n8\\nLoadObjectLayer 1 10000000 Prop.lwo\\n")
points = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
faces = [[0, 1, 2, 3]]
def model(points, faces):
    op.mesh_set(points, faces, item=item, materials=["Paint"] * len(faces),
                uvs={"Atlas": [[points[i][:2] for i in f] for f in faces]})
model(points, faces)
link.run(op, "create", file=str(path))
link.run(op, "reconnect", shot_path=str(shot))
model(points + [(.5, .5, .25)], [[0,1,4], [1,2,4], [2,3,4], [3,0,4]])
tag = op.tag(item, link.TAG)
before = op.history()
plan = open_model.prepare(op, [item])
assert plan.topology and plan.changed == ("geometry", "uv")
assert tag == op.tag(item, link.TAG) and op.history() == before
updated = root / "New.lwo"
record = plan.next_link(updated, shot)
assert not updated.exists()
updated.write_bytes(plan.data)
mesh = op.file_meshes(updated)["meshes"][0]
assert len(mesh["polygons"]) == len(mesh["uvs"]["Atlas"]) == 4
assert mesh["materials"] == ["Paint"] * 4
assert record.to_json() != tag
""")
