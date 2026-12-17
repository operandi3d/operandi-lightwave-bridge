"""Keep the saved Layout shot and pending edits through link and sync changes."""
import json
import os
from pathlib import Path
from unittest.mock import patch

from test_revisions import ShotFixture, PLAIN, SHOT
from test_link import LinkError, lwo3, sync, write_lwo3

CAMERA = b"CameraMotion\nZoomFactor 42\n"
CHECKPOINT = "b" * 32


class SavedShotTests(ShotFixture):
    def send_separately(self):
        self.move(self.hat)
        self.run_link("send")
        self.host.selected = [self.body]
        self.move(self.body)
        self.run_link("send")
        latest = Path(self.record(self.body).shot).read_bytes()
        self.assertIn(CAMERA, latest)
        self.assertIn(Path(self.record(self.hat).object).as_posix().encode(), latest)
        self.assertEqual(self.record(self.body).shot, self.record(self.hat).shot)

    def checkpoint(self):
        obj = self.folder / ("Hat-checkpoint-" + CHECKPOINT + ".lwo")
        scene = self.folder / ("Saved Shot-checkpoint-" + CHECKPOINT + ".lws")
        obj.write_bytes(Path(self.record(self.hat).object).read_bytes())
        scene.write_bytes(SHOT.replace(b"Hat.lwo", obj.name.encode()) + CAMERA)
        return obj, scene

    def sync_review(self):
        self.addCleanup(setattr, sync, "_paired", None)
        watch = "a" * 32
        invite = self.folder / ("Saved Shot-watch-" + watch + ".lwobs")
        obj = Path(self.record(self.hat).object)
        info = dict(version=1, watch=watch, target="10000001",
                    object_key=sync.key(str(obj)), shot_key=sync.key(str(self.shot)),
                    object_sha=lwo3.digest(obj.read_bytes()), shot_sha=lwo3.digest(SHOT))
        invite.write_text(json.dumps(info))
        sync.pair(self.host, str(invite))
        copy, scene = self.checkpoint()
        notice = dict(peer=json.loads(invite.with_suffix(".lwack").read_text()), events=5,
                      checkpoint=CHECKPOINT, object_sha=lwo3.digest(copy.read_bytes()),
                      shot_sha=lwo3.digest(scene.read_bytes()))
        invite.with_suffix(".lwnote").write_text(json.dumps(notice))
        self.move(self.hat)
        sync.check(self.host)
        return invite

    def test_reconnect_after_save_as(self):
        take = self.folder / "Layout Save As.lws"
        take.write_bytes(SHOT + CAMERA)
        self.run_link("reconnect", shot_path=str(take))
        self.send_separately()

    def test_reject_missing_sibling_when_switching_shots(self):
        take = self.folder / "Without Body.lws"
        take.write_bytes(SHOT.replace(b"Body.lwo", b"Other.lwo"))
        self.refuse("reconnect", "does not reference", shot_path=str(take))

    def test_follow_manual_checkpoint(self):
        obj, scene = self.checkpoint()
        self.run_link("checkpoint", file=str(obj), shot_path=str(scene))
        self.send_separately()

    def test_follow_paired_checkpoint(self):
        self.sync_review()
        sync.apply(self.host, "geometry", "", False)
        sync.stop(self.host)
        self.send_separately()

    def test_sync_refuses_changed_invitation_acknowledgement_or_notice(self):
        invite = self.sync_review()
        for suffix in (".lwobs", ".lwack", ".lwnote"):
            record = invite.with_suffix(suffix)
            previous = record.read_bytes()
            record.write_text("{}")
            before = self.snapshot()
            with self.assertRaises(LinkError):
                sync.apply(self.host, "geometry", "", False)
            self.assertEqual(before, self.snapshot())
            record.write_bytes(previous)
            sync.check(self.host)

    def test_sync_refuses_later_layout_save(self):
        self.sync_review()
        self.shot.write_bytes(SHOT + b"ZoomFactor 88\n")
        before = self.snapshot()
        with self.assertRaisesRegex(LinkError, "saved pair changed"):
            sync.apply(self.host, "geometry", "", False)
        self.assertEqual(before, self.snapshot())

    def test_regular_actions_cannot_invalidate_pair(self):
        self.sync_review()
        for action in ("reconnect", "receive", "detach", "ownLayout"):
            self.refuse(action, "Stop Sync")
        self.host.selected = [self.body]
        self.refuse("reconnect", "Stop Sync", shot_path=str(self.shot))

    def test_reconnect_preserves_pending_edit_or_refuses_older_object(self):
        path = Path(self.record(self.hat).object)
        copy = self.folder / "Earlier.lwo"
        copy.write_bytes(path.read_bytes())
        earlier = self.folder / "Earlier.lws"
        earlier.write_bytes(SHOT.replace(b"Hat.lwo", b"Earlier.lwo"))
        moved = dict(PLAIN, points=[(8, 8, 8)] + PLAIN["points"][1:])
        path.write_bytes(write_lwo3([moved]))
        self.refuse("reconnect", "pending Layout", file=str(copy), shot_path=str(earlier))
        latest = self.folder / "Later.lws"
        latest.write_bytes(SHOT + CAMERA)
        self.run_link("reconnect", file=str(path), shot_path=str(latest))
        self.assertIn("geometry (Layout)", self.run_link("status"))
        self.assertEqual(self.record(self.body).shot, str(latest))

    def test_alias_of_linked_object_cannot_hide_rigged_use(self):
        alias = self.folder / "HAT.lwo"
        if not alias.exists():
            os.link(self.record(self.hat).object, alias)
        self.shot.write_bytes(SHOT.replace(
            b"AddCamera", b"LoadObjectLayer 1 10000003 HAT.lwo\nAddBone 40000003\nAddCamera"))
        self.split()
        self.refuse("status", "references changed")

    def test_reconnect_through_alias_keeps_links_together(self):
        alias = self.folder / "SAVED SHOT.lws"
        if not alias.exists():
            os.link(self.shot, alias)
        self.run_link("reconnect", shot_path=str(alias))
        self.move(self.hat)
        self.run_link("send")
        self.assertEqual(self.record(self.hat).shot, self.record(self.body).shot)

    def test_pose_cannot_replace_base_on_send_or_hide_edit_on_receive(self):
        posed = dict(PLAIN, points=[(1, 1, 2)] + PLAIN["points"][1:])
        def export(path, **kwargs):
            Path(path).write_bytes(write_lwo3([evaluated]))
            return []
        with patch.object(self.host, "export_file", export):
            evaluated = posed
            self.refuse("send", "base mesh")
            self.move(self.hat)
            Path(self.record(self.hat).object).write_bytes(write_lwo3([posed]))
            evaluated = PLAIN
            self.refuse("receive", "base mesh")
            self.assertEqual(self.host.mesh_get(self.hat)["points"][1], (2., 0., 0.))

    def test_reject_scripted_rewind_of_shot(self):
        self.move(self.hat)
        self.run_link("send")
        self.host.selected = [self.body]
        self.move(self.body)
        self.refuse("send", "Reconnect", shot_path=str(self.shot))
