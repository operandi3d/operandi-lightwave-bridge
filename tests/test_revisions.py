"""Saved-shot updates on original generated files. No running host required."""
import copy
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_link import Host, QUAD, LinkError, chunk, link, lwo3, read_lwo3, string, write_lwo3
import lwo_link
from lwo_link import dependencies, files, revisions, sync, topology

PLAIN = {"points": QUAD["points"], "polygons": QUAD["polygons"]}
SPLIT = dict(points=PLAIN["points"] + [(0.5, 0.5, 0.25)],
             polygons=[[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]])
SHOT = (b"LWSC\r\n8\r\nLoadObjectLayer 1 10000000 Body.lwo\r\n"
        b"ObjectMotion\r\nAddBone 40000000\r\nBoneName Jaw\r\n"
        b"Plugin Test\r\nLoadObjectLayer 1 10000001 Hat.lwo\r\nEndPlugin\r\n"
        b'LoadObjectLayer 1 10000001 "Hat.lwo"\r\nObjectMotion\r\n'
        b"LoadObjectLayer 1 10000002 Hat.lwo\r\nAddCamera 30000000\r\n")


class ShotFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(revisions.cancel)
        self.folder = Path(tmp.name).resolve()
        self.host = Host()
        self.shot = self.folder / "Saved Shot.lws"
        self.shot.write_bytes(SHOT)
        self.body = self.add("Body", QUAD)
        self.hat = self.add("Hat", PLAIN)

    def add(self, name, mesh):
        item = self.host.add(copy.deepcopy(mesh))
        self.host.selected = [item]
        self.run_link("create", file=str(self.folder / (name + ".lwo")))
        self.run_link("reconnect", shot_path=str(self.shot))
        return item

    def run_link(self, action, **args):
        return link.run(self.host, action, **args)

    def record(self, item):
        return link.Link.from_json(self.host.tags[item][link.TAG])

    def move(self, item):
        self.host.meshes[item]["points"][1] = (2., 0., 0.)

    def split(self):
        self.host.meshes[self.hat].update(copy.deepcopy(SPLIT))

    def snapshot(self):
        return (copy.deepcopy(self.host.tags),
                {path: path.read_bytes() for path in self.folder.iterdir()})

    def refuse(self, action, reason, **args):
        before = self.snapshot()
        with self.assertRaisesRegex(LinkError, reason):
            self.run_link(action, **args)
        self.assertEqual(before, self.snapshot())


class RevisionTests(ShotFixture):
    def test_atomic_tags_require_verified_host_capability_before_publication(self):
        records = [self.record(self.body), self.record(self.hat)]
        for flag, put_items in ((False, self.host.put_items), (True, None)):
            with self.subTest(flag=flag):
                self.host.PUT_ITEMS_TAG_ONLY_PRESERVES_SELECTION = flag
                batch = files.Batch()
                batch.add(str(self.folder / "New.lws"), SHOT)
                before = self.snapshot()
                with patch.object(self.host, "put_items", put_items):
                    with self.assertRaisesRegex(LinkError, "Use a saved revision"):
                        revisions.require_atomic_tags(self.host, records)
                    with self.assertRaisesRegex(LinkError, "Use a saved revision"):
                        revisions.publish(self.host, batch, records, atomic=True)
                self.assertEqual(before, self.snapshot())

    def test_atomic_publication_uses_one_batch_for_all_link_tags(self):
        records = [self.record(self.body), self.record(self.hat)]
        for record in records:
            record.advance(["geometry"])
        self.host.PUT_ITEMS_TAG_ONLY_PRESERVES_SELECTION = True
        self.assertTrue(revisions.require_atomic_tags(self.host, records))
        with patch.object(self.host, "set_tag", side_effect=AssertionError("partial tag write")):
            with patch.object(self.host, "put_items", wraps=self.host.put_items) as put:
                revisions.publish(self.host, files.Batch(), records, atomic=True)
        put.assert_called_once_with(
            [{"item": item, "tags": {link.TAG: record.to_json()}}
             for item, record in zip((self.body, self.hat), records)],
            label="Update Layout links")
        self.assertEqual(self.record(self.body).to_json(), records[0].to_json())
        self.assertEqual(self.record(self.hat).to_json(), records[1].to_json())

    def test_single_tag_on_legacy_host_does_not_use_batch_tag_api(self):
        record = self.record(self.body)
        record.advance(["geometry"])
        self.assertFalse(revisions.require_atomic_tags(self.host, [record]))
        with patch.object(self.host, "put_items", side_effect=AssertionError("batch tag write")):
            revisions.publish(self.host, files.Batch(), [record], atomic=True)
        self.assertEqual(self.record(self.body).to_json(), record.to_json())

    @unittest.skipIf(sys.version_info < (3, 11), "Panel manifest needs tomllib")
    def test_panel_commands_review_cancel_and_send(self):
        import tomllib
        kit = Path(__file__).resolve().parents[1] / "kits" / "lwo_link"
        panels = tomllib.loads((kit / "kit.toml").read_text(encoding="utf8"))["panel"]
        transfer = next(p for p in panels if p["id"] == "transfer")
        buttons = {b["label"]: b["command"].split() for b in transfer["button"]}
        messages = []
        self.host.panel_set = lambda panel, key, value: messages.append((panel, key, value))
        self.host.CommandError = RuntimeError

        def press(label):
            command, *arguments = buttons[label]
            self.assertEqual(command, "lwo_link.link")
            lwo_link.link(**dict(arg.split(":", 1) for arg in arguments))
            self.assertEqual(messages[-1][:2], ("lwo_link.transfer", "status"))
            return messages[-1][2]

        self.split()
        before = self.snapshot()
        with patch.dict(sys.modules, {"operandi": self.host}), patch("builtins.print"):
            self.assertIn("10000001:1", press("Check Changes"))
            press("Cancel Model Check")
            with self.assertRaisesRegex(LinkError, "Check Changes"):
                press("Send Model Changes")
            self.assertIn("Check Changes", messages[-1][2])
            self.assertEqual(before, self.snapshot())
            press("Check Changes")
            self.assertIn("Open this shot", press("Send Model Changes"))
        self.assertNotEqual(self.record(self.hat).shot, str(self.shot))

    def test_pose_or_stack_cannot_silently_replace_the_base_shape(self):
        self.split()
        self.run_link("status")
        posed = dict(SPLIT, points=[(0, 0, 2)] + SPLIT["points"][1:])
        with patch.object(self.host, "file_meshes", return_value={"meshes": [posed]}):
            self.refuse("sendModel", "base mesh")

    def test_two_objects_one_shot_retains_latest_layout_edits_and_all_uses(self):
        self.host.selected = [self.body, self.hat]
        self.move(self.body)
        self.move(self.hat)
        latest = SHOT + b"CameraMotion\r\nZoomFactor 2\r\n"
        self.shot.write_bytes(latest)
        before = self.snapshot()
        self.refuse("send", "Check Changes")
        status = self.run_link("status")
        self.assertIn(str(self.shot), status)
        self.assertIn("2 shot use", status)
        self.assertEqual(before, self.snapshot())
        self.run_link("send")
        a, b = self.record(self.body), self.record(self.hat)
        self.assertEqual(a.shot, b.shot)
        self.assertEqual(len(list(self.folder.glob("*-op-*.lws"))), 1)
        expected = latest.replace(b'Body.lwo', Path(a.object).as_posix().encode())
        expected = expected.replace(b'"Hat.lwo"', b'"' + Path(b.object).as_posix().encode() + b'"')
        expected = expected.replace(b'10000002 Hat.lwo', b'10000002 ' + Path(b.object).as_posix().encode())
        self.assertEqual(Path(b.shot).read_bytes(), expected)
        for path, raw in before[1].items():
            self.assertEqual(path.read_bytes(), raw)

    def test_separate_sends_follow_the_latest_shot_and_keep_pending_changes(self):
        self.move(self.body)
        self.move(self.hat)
        before = self.record(self.body)
        self.run_link("send")
        following = self.record(self.body)
        self.assertEqual(following.object, before.object)
        self.assertEqual(following.local, before.local)
        self.assertEqual(following.remote, before.remote)
        self.assertEqual(following.shot, self.record(self.hat).shot)
        self.host.selected = [self.body]
        self.assertIn("geometry (Operandi)", self.run_link("status"))
        self.run_link("send")
        a, b = self.record(self.body), self.record(self.hat)
        self.assertEqual(a.shot, b.shot)
        self.assertIn(Path(a.object).as_posix().encode(), Path(b.shot).read_bytes())
        self.assertIn(Path(b.object).as_posix().encode(), Path(a.shot).read_bytes())

    def test_geometry_change_and_remodel_together_leave_layout_weights_alone(self):
        self.split()
        self.move(self.body)
        self.host.selected = [self.hat, self.body]
        layout = copy.deepcopy(QUAD)
        layout["weights"]["Weight"][0] = .75
        Path(self.record(self.body).object).write_bytes(write_lwo3([layout]))
        self.assertIn("4 → 5 points", self.run_link("status"))
        self.run_link("sendModel")
        a, b = self.record(self.body), self.record(self.hat)
        self.assertEqual(a.shot, b.shot)
        self.assertEqual(read_lwo3(Path(a.object).read_bytes())[0]["weights"], layout["weights"])
        self.assertEqual(read_lwo3(Path(b.object).read_bytes())[0]["polygons"], SPLIT["polygons"])
        self.assertIn("weights (Layout)", self.run_link("status"))
        self.host.selected = [self.hat]
        self.move(self.hat)
        self.run_link("send")
        self.assertIn("up to date", self.run_link("status"))

    def test_rebuilt_prop_keeps_layout_shading_and_pending_material_edits(self):
        self.split()
        path = Path(self.record(self.hat).object)
        surface = lwo3.form(b"SURF", chunk(b"    ", string(b"Default") + string(b""))
                            + chunk(b"SMAN", struct.pack(">f", .8))
                            + lwo3.form(b"NODS", chunk(b"TEXT", string(b"Layout network"))))
        clip = lwo3.form(b"CLIP", chunk(b"TEXT", string(b"Layout image")))
        edited = lwo3.form(b"LWO3", path.read_bytes()[12:] + clip + surface)
        path.write_bytes(edited)
        self.assertIn("materials (Layout)", self.run_link("status"))
        self.run_link("sendModel")
        self.assertEqual(path.read_bytes(), edited)
        result = Path(self.record(self.hat).object).read_bytes()
        self.assertEqual(result, lwo3.form(b"LWO3", write_lwo3([SPLIT])[12:] + clip + surface))
        self.assertIn("materials (Layout)", self.run_link("status"))

    def test_layout_object_save_after_check_requires_another_check(self):
        self.split()
        self.run_link("status")
        path = Path(self.record(self.hat).object)
        path.write_bytes(lwo3.form(b"LWO3", path.read_bytes()[12:] + chunk(b"TEXT", b"Layout")))
        self.refuse("sendModel", "Check Changes")

    def test_refuse_incomplete_mixed_or_duplicate_selections(self):
        self.host.selected = []
        self.refuse("status", "Select")
        self.host.selected = [self.hat, self.host.add(PLAIN)]
        self.refuse("send", "Select")
        self.host.tags[self.host.selected[-1]] = dict(self.host.tags[self.hat])
        self.refuse("status", "mismatched")
        other = self.folder / "Other.lws"
        other.write_bytes(SHOT)
        r = self.record(self.hat)
        r.shot = str(other)
        link.save(self.host, r)
        self.host.selected = [self.hat, self.body]
        self.refuse("status", "one saved")

    def test_reject_an_edited_shot_model_or_selection_after_review(self):
        self.split()
        self.refuse("sendModel", "Check Changes")
        self.run_link("status")
        self.shot.write_bytes(SHOT + b"CurrentFrame 10\n")
        self.refuse("sendModel", "Check Changes")
        self.run_link("status")
        self.move(self.hat)
        self.refuse("sendModel", "Check Changes")
        self.run_link("status")
        self.host.selected.append(self.body)
        self.refuse("sendModel", "Check Changes")
        self.run_link("status")
        self.run_link("cancelModel")
        self.refuse("sendModel", "Check Changes")

    def test_assignment_button_cannot_remap_changed_polygons(self):
        self.split()
        self.run_link("status")
        self.refuse("sendAssignments", "faces changed")

    def test_no_implicit_rebuild_even_with_conflict_override(self):
        self.split()
        self.run_link("status")
        self.refuse("send", "Topology", replace=True)
        self.refuse("sendModel", "Check Changes")
        self.run_link("ownLayout", channels="geometry")
        self.refuse("status", "Layout owns geometry")

    def test_reject_pending_remote_geometry_or_shot_reference_changes(self):
        self.split()
        path = Path(self.record(self.hat).object)
        moved = dict(PLAIN, points=[(0, 0, 1)] + PLAIN["points"][1:])
        path.write_bytes(write_lwo3([moved]))
        self.refuse("status", "Layout changed geometry")
        path.write_bytes(write_lwo3([SPLIT]))
        self.refuse("status", "Layout changed topology")
        self.shot.write_bytes(SHOT.replace(b"10000002", b"10000005"))
        self.refuse("status", "references changed")

    def test_reject_rig_cache_morph_target_and_unknown_plugin_on_any_use(self):
        self.split()
        for block, reason in [(b"AddBone 40000001", "skeleton"),
                              (b"Plugin MeshDeformerHandler 1 MD_Reader\nEndPlugin", "plug-in"),
                              (b"Plugin MeshModifierHandler 2 Custom\nEndPlugin", "plug-in"),
                              (b"PointCache path.mdd", "cache")]:
            self.shot.write_bytes(SHOT.replace(b"AddCamera", block + b"\nAddCamera"))
            self.refuse("status", reason)
        self.shot.write_bytes(SHOT.replace(b"BoneName Jaw", b"BoneName Jaw\nMorphTarget 10000001"))
        self.refuse("status", "morph")

    def test_active_pair_on_sibling_blocks_publication(self):
        self.move(self.hat)
        peer = dict(link=self.record(self.body).token)
        with patch.object(sync, "_paired", sync.Paired("test", {}, peer, self.record(self.body))):
            self.refuse("send", "Stop Sync")

    def test_conflict_in_second_object_does_not_publish_first(self):
        self.move(self.body)
        self.move(self.hat)
        self.host.selected = [self.body, self.hat]
        path = Path(self.record(self.hat).object)
        path.write_bytes(write_lwo3([dict(PLAIN, points=[(0, 0, 1)] + PLAIN["points"][1:])]))
        self.run_link("status")
        self.refuse("send", "receiving side")

    def test_failed_sync_to_disk_does_not_leave_temp_files(self):
        self.move(self.hat)
        with patch.object(files.os, "fsync", side_effect=OSError("disk full")):
            self.refuse("send", "disk full")

    def test_cleanup_spares_a_new_shot_and_its_objects_if_someone_edited_it(self):
        self.move(self.hat)

        def fail(host, record):
            Path(record.shot).write_bytes(b"edited externally")
            raise LinkError("test interruption")

        with patch.object(link, "save", fail):
            with self.assertRaisesRegex(LinkError, "interruption"):
                self.run_link("send")
        self.assertEqual(next(self.folder.glob("*-op-*.lws")).read_bytes(), b"edited externally")
        self.assertTrue(next(self.folder.glob("*-op-*.lwo")).exists())
        self.assertEqual(self.record(self.hat).shot, str(self.shot))
        self.assertEqual(self.shot.read_bytes(), SHOT)

    def test_shot_publish_failure_rolls_back_new_objects_and_keeps_originals(self):
        self.move(self.body)
        self.move(self.hat)
        self.host.selected = [self.body, self.hat]
        self.run_link("status")
        real = os.link

        def fail_on_shot(src, dst):
            if dst.endswith(".lws"):
                raise OSError("test publication failure")
            real(src, dst)

        with patch.object(files.os, "link", fail_on_shot):
            self.refuse("send", "publication failure")


class TopologyTests(unittest.TestCase):
    def test_disabled_layout_defaults_are_safe_on_an_unrigged_prop(self):
        scene = (b"LoadObjectLayer 1 10000001 Ball.lwo\n"
                 b"Plugin MeshDeformerHandler 1 _Morphing\nMorphTarget 0\nEndPlugin\nPluginEnabled 0\n"
                 b"Plugin MeshDeformerHandler 2 _Bones\nEndPlugin\n"
                 b"Plugin MeshModifierHandler 3 _Subdivision\nEndPlugin\n"
                 b"Plugin MeshDeformerHandler 4 _NodalDisplacement\nEndPlugin\nPluginEnabled 0\n"
                 b"RadiosityCacheModulus 1\nRadiosityCacheFilePath Lights.cache\n")
        dependencies.check(scene, ["10000001:1"], {0})

    def test_assignment_updates_match_surface_names_and_preserve_layout_records(self):
        def two_faces(tags, indices, shading):
            body = chunk(b"TAGS", b"".join(string(t) for t in tags))
            for c in lwo3.read(write_lwo3([dict(PLAIN, polygons=[[0, 1, 2], [2, 3, 0]])])[12:]):
                if c.id == b"PTAG":
                    body += chunk(b"PTAG", b"SURF" + struct.pack(">4H", 0, indices[0], 1, indices[1]))
                elif c.id != b"TAGS":
                    body += c.raw
            for tag in tags:
                body += lwo3.form(b"SURF", chunk(b"    ", string(tag) + string(b""))
                                  + chunk(b"SMAN", struct.pack(">f", shading)))
            return lwo3.form(b"LWO3", body)
        old = two_faces([b"Gold", b"Silver"], (0, 1), 1.)
        new = two_faces([b"Silver", b"Gold"], (0, 1), 0.)
        record = link.Link(remote=lwo3.inspect(old))
        result, _, _ = topology.rebuild(record, old, new, None)
        self.assertEqual(result, two_faces([b"Gold", b"Silver"], (1, 0), 1.))

    def test_rebuilding_one_layer_leaves_a_rigged_layer_in_the_same_object_intact(self):
        old = write_lwo3([QUAD, PLAIN])
        new = write_lwo3([QUAD, SPLIT])
        record = link.Link(remote=lwo3.inspect(old), targets=["10000000:1", "10000001:2"])
        scene = (b"LWSC\n8\nLoadObjectLayer 1 10000000 Body.lwo\nAddBone 40000000\n"
                 b"LoadObjectLayer 2 10000001 Body.lwo\n")
        self.assertEqual(topology.rebuild(record, old, new, scene)[0], new)

    def test_reject_new_surface(self):
        old = write_lwo3([PLAIN])
        new = old.replace(b"Default", b"Another")
        with self.assertRaisesRegex(LinkError, "surfaces already used"):
            topology.rebuild(link.Link(remote=lwo3.inspect(old)), old, new, None)

    def test_remodel_preserves_uv_seams_and_rejects_unmapped_point_data(self):
        def mapped(mesh, index):
            uv = b"TXUV\0\2UV\0\0" + struct.pack(">HHff", 0, index, .5, .5)
            return lwo3.form(b"LWO3", write_lwo3([mesh])[12:] + chunk(b"VMAD", uv))
        old, new = mapped(PLAIN, 0), mapped(SPLIT, 3)
        record = link.Link(remote=lwo3.inspect(old), targets=["10000001:1"])
        result, keys, _ = topology.rebuild(record, old, new, SHOT)
        self.assertEqual(new, result)
        self.assertIn("uv", keys)
        with self.assertRaisesRegex(LinkError, "WGHT"):
            topology.rebuild(record, write_lwo3([QUAD]), new, SHOT)
        with self.assertRaisesRegex(LinkError, "Attach"):
            topology.rebuild(record, old, new, None)
