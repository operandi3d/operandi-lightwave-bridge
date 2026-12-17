"""Drive the Update Layout kit commands with a private synthetic companion."""
import contextlib
import copy
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from host_recipe import HOST, run_recipe
from test_open_model import ModelHost
from test_revisions import PLAIN
import lwo_link
from lwo_link import object_link, open_layout, shot


class ClientHost(ModelHost):
    CommandError = RuntimeError

    def __init__(self):
        super().__init__()
        self.steps = []
        self.mark = 0
        self.live_tool = False
        self.status = {}

    def tag(self, item, kind):
        return self.tags[item].get(kind, "")

    def set_tag(self, item, kind, value):
        if self.live_tool:
            raise self.CommandError("Finish the active tool first")
        if self.tag(item, kind) != value:
            self.mark += 1
            self.steps.append((self.mark, copy.deepcopy(self.tags)))
            super().set_tag(item, kind, value)

    def history(self):
        return {"mark": self.mark, "undo": [{"mark": mark} for mark, _ in self.steps],
                "redo": []}

    def undo(self, count=1):
        for _ in range(count):
            _, self.tags = self.steps.pop()
            self.mark += 1

    def panel_set(self, panel, key, message):
        self.status[panel, key] = message


class OpenLayoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.inbox = self.root / "Inbox"
        self.inbox.mkdir()
        self.wire = open_layout.wire
        inbox = patch.object(self.wire, "inbox", return_value=str(self.inbox))
        inbox.start()
        self.addCleanup(inbox.stop)
        open_layout.cancel()
        self.addCleanup(open_layout.cancel)

        self.host = ClientHost()
        self.item = self.host.add(copy.deepcopy(PLAIN))
        self.host.selected = [self.item]
        self.model = self.root / "Prop.lwo"
        self.shot = self.root / "Scene.lws"
        self.original_scene = b"LWSC\n8\nLoadObjectLayer 1 10000000 Prop.lwo\nObjectMotion\n"
        self.shot.write_bytes(self.original_scene)
        object_link.run(self.host, "create", file=str(self.model))
        object_link.run(self.host, "reconnect", shot_path=str(self.shot))
        self.key = self.wire.new_id()
        self.move_point(2.)

    def record(self):
        return object_link.Link.from_json(self.host.tag(self.item, object_link.TAG))

    def move_point(self, x):
        self.host.meshes[self.item]["points"][1] = (x, 0, 0)

    def press(self, action):
        with patch.dict(sys.modules, {"operandi": self.host}), contextlib.redirect_stdout(None):
            lwo_link.link(action=action)
        return self.host.status["lwo_link.transfer", "status"]

    def refuse(self, action, error, reason):
        before = self.host.history(), self.record().to_json()
        with self.assertRaisesRegex(error, reason):
            self.press(action)
        self.assertRegex(self.host.status["lwo_link.transfer", "status"], reason)
        self.assertEqual(before, (self.host.history(), self.record().to_json()))

    def invite(self, key=None, record=None, target="10000000"):
        key = key or self.key
        record = record or self.record()
        card = self.wire.invite(key, record.shot, record.object, target, str(self.shot))
        entry = self.wire.path(key, "listen")
        if os.path.lexists(entry):
            os.remove(entry)
        self.wire.message(entry, card)
        return entry

    def pending(self):
        return self.wire.path(self.record().token, "pending")

    def respond(self, *, corrupt_hash=False, status="updated", active_card=True):
        wire = self.wire
        current = self.record()
        request_path = wire.path(self.key, "request")
        request = wire.load(request_path)
        os.remove(request_path)
        ticket = request["ticket"]
        reply = dict(version=wire.VERSION, key=self.key, ticket=ticket, status=status)
        if status == "updated":
            data = wire.read(wire.path(ticket, "model"))
            model = wire.sibling(current.object, ticket, "lwo")
            scene_path = wire.sibling(current.shot, ticket, "lws")
            scene = shot.stage(Path(current.shot).read_bytes(), current.object, model,
                               str(self.root))
            wire.publish(model, data)
            wire.publish(scene_path, scene)
            if active_card:
                self.invite(record=object_link.Link(object=model, shot=scene_path))
            reply.update(model_sha=wire.digest(b"wrong" if corrupt_hash else data),
                         shot_sha=wire.digest(scene))
        else:
            reply["reason"] = "Layout refused the prop"
        wire.message(wire.path(ticket, "reply"), reply)

    def paired(self):
        self.invite()
        before = self.host.history()
        self.assertIn("Connected to Layout item 10000000", self.press("openPair"))
        self.assertEqual(self.host.history(), before)

    @unittest.skipIf(sys.version_info < (3, 11), "Panel manifest needs tomllib")
    def test_open_shot_panel_actions_route_to_client(self):
        import tomllib

        kit = Path(__file__).resolve().parents[1] / "kits" / "lwo_link"
        panels = tomllib.loads((kit / "kit.toml").read_text(encoding="utf8"))["panel"]
        transfer = next(panel for panel in panels if panel["id"] == "transfer")
        actions = {button["label"]: button["command"]
                   for button in transfer["button"] if button.get("section") == "Open Layout Shot"}
        for label, action in (("Check Connection", "openPair"), ("Update Layout", "openSend"),
                              ("Check Last Update", "openConfirm")):
            self.assertEqual(actions[label], "lwo_link.link action:" + action)
        self.invite()
        self.assertIn("Connected to Layout", self.press(actions["Check Connection"].split(":")[1]))

    def test_pairing_requires_matching_fresh_card_and_explicit_review(self):
        self.refuse("openPair", object_link.LinkError, "Operandi Connect")
        wrong_item = self.invite(target="10000001")
        self.refuse("openPair", object_link.LinkError, "Operandi Connect")
        os.remove(wrong_item)
        stale = self.invite()
        earlier = time.time() - self.wire.STALE - 1
        os.utime(stale, (earlier, earlier))
        self.refuse("openPair", object_link.LinkError, "Operandi Connect")
        self.invite()
        other = self.invite(key=self.wire.new_id())
        self.refuse("openPair", object_link.LinkError, "Multiple Layout sessions")
        os.remove(other)
        self.refuse("openSend", object_link.LinkError, "Check Connection")
        self.assertFalse(list(self.inbox.glob("*.request")))

    def test_changed_scene_or_invalid_selection_stops_before_request(self):
        self.paired()
        self.shot.write_bytes(self.original_scene + b"CurrentFrame 12\n")
        self.refuse("openSend", object_link.LinkError, "connected files changed")
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.host.selected = []
        self.refuse("openSend", object_link.LinkError, "original linked mesh")

    def test_active_tool_does_not_submit_or_add_history(self):
        self.paired()
        self.host.live_tool = True
        self.refuse("openSend", self.host.CommandError, "active tool")
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.assertFalse(os.path.lexists(self.pending()))

    def test_verified_reply_advances_link_once_and_allows_repeat(self):
        self.paired()
        before = self.record()
        mark = self.host.mark
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond()):
            self.assertIn("Updated the open Layout prop", self.press("openSend"))
            first = self.record()
            self.assertEqual(first.revision, before.revision + 1)
            self.assertEqual(self.host.mark, mark + 1)
            self.assertFalse(os.path.lexists(self.pending()))
            self.assertEqual(self.shot.read_bytes(), self.original_scene)
            self.assertIn(Path(first.object).as_posix().encode(), Path(first.shot).read_bytes())
            with patch.object(open_layout, "_wait", side_effect=AssertionError("duplicate send")):
                self.assertIn("Up to date", self.press("openSend"))
            self.assertEqual(self.host.mark, mark + 1)
            self.move_point(3.)
            self.assertIn("Updated the open Layout prop", self.press("openSend"))
        second = self.record()
        self.assertEqual(second.revision, first.revision + 1)
        self.assertEqual(self.host.mark, mark + 2)
        self.host.undo()
        self.assertEqual(self.record().to_json(), first.to_json())
        self.refuse("openSend", object_link.LinkError, "Operandi Connect")
        self.assertTrue(Path(second.object).is_file())
        self.assertTrue(Path(second.shot).is_file())

    def test_pending_request_blocks_resend_and_can_finish_from_late_reply(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.assertTrue(os.path.lexists(self.pending()))
        request = self.wire.load(self.pending())
        self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.assertEqual(request, self.wire.load(self.pending()))
        self.respond()
        self.move_point(4.)
        self.refuse("openConfirm", object_link.LinkError, "model changed")
        self.move_point(2.)
        self.assertIn("Updated the open Layout prop", self.press("openConfirm"))
        self.assertFalse(os.path.lexists(self.pending()))
        self.assertIn("No unconfirmed update", self.press("openConfirm"))

    def test_source_changed_while_waiting_keeps_native_tags_and_history(self):
        self.paired()

        def external_save(path):
            self.respond()
            self.shot.write_bytes(self.original_scene + b"CurrentFrame 5\n")

        with patch.object(open_layout, "_wait", side_effect=external_save):
            self.refuse("openSend", object_link.LinkError, "changed during transfer")
        self.assertTrue(os.path.lexists(self.pending()))
        self.assertIn(b"CurrentFrame 5", self.shot.read_bytes())

    def test_revert_and_send_again_only_change_layout_geometry_and_link(self):
        self.paired()
        self.refuse("openRevert", object_link.LinkError, "No previous update")
        original = self.record()
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond()):
            self.press("openSend")
            updated = self.record()
            self.assertIn("Reverted", self.press("openRevert"))
            self.assertEqual(original.local, self.record().local)
            self.assertEqual(original.remote, self.record().remote)
            self.assertEqual(self.host.meshes[self.item]["points"][1][0], 2.)
            self.press("openSend")
        self.assertEqual(updated.local, self.record().local)
        self.assertEqual(updated.remote, self.record().remote)

    def test_reopened_original_must_match_both_verified_siblings(self):
        self.paired()
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond()):
            self.press("openSend")
        current = self.record()
        self.shot.write_bytes(Path(current.shot).read_bytes())
        current.shot = str(self.shot)
        self.invite(record=current)
        open_layout.cancel()
        self.assertIn(str(self.shot), self.press("openPair"))
        self.shot.write_bytes(self.original_scene)
        self.invite(record=current)
        self.refuse("openPair", object_link.LinkError, "files changed")

    def test_pending_revert_survives_kit_restart(self):
        self.paired()
        initial = self.record()
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond()):
            self.press("openSend")
        with patch.object(open_layout, "_wait"):
            self.refuse("openRevert", object_link.LinkError, "unconfirmed")
        self.respond()
        open_layout.cancel()
        self.assertIn("Reverted", self.press("openConfirm"))
        self.assertEqual(self.record().local, initial.local)

    def test_cancel_unclaimed_is_final_even_if_layout_never_returns(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        ticket = self.wire.load(self.pending())["ticket"]
        self.assertIn("Cancelled", self.press("openCancel"))
        self.assertFalse(os.path.lexists(self.pending()))
        self.assertTrue(os.path.exists(self.wire.path(ticket, "cancel")))
        self.assertFalse(os.path.exists(self.wire.path(ticket, "model")))
        self.paired()

    def test_independent_verified_receipt_recovers_missing_reply(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.respond()
        ticket = self.wire.load(self.pending())["ticket"]
        os.rename(self.wire.path(ticket, "reply"), self.wire.path(ticket, "verified"))
        self.assertIn("Updated the open Layout prop", self.press("openConfirm"))
        self.assertIn("No unconfirmed update", self.press("openConfirm"))

    def test_recovery_message_after_local_edits_does_not_require_reexport(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.respond(status="recovery")
        self.move_point(4.)
        open_layout.cancel()
        self.refuse("openConfirm", object_link.LinkError, "Layout refused the prop")
        self.assertFalse(os.path.lexists(self.pending()))

    def test_refused_or_corrupt_reply_preserves_native_history(self):
        self.paired()
        with patch.object(open_layout, "_wait",
                          side_effect=lambda path: self.respond(status="refused")):
            self.refuse("openSend", object_link.LinkError, "Layout refused the prop")
        self.assertFalse(os.path.lexists(self.pending()))
        self.paired()
        with patch.object(open_layout, "_wait",
                          side_effect=lambda path: self.respond(corrupt_hash=True)):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.assertTrue(os.path.lexists(self.pending()))


@unittest.skipUnless(HOST, "Set OPERANDI_MCP for the native recipe")
class NativeOpenLayoutTests(unittest.TestCase):
    def test_rewriting_the_literal_link_tag_makes_no_undo_step(self):
        run_recipe(self, """
item = op.create_item("mesh", name="Prop")
op.select_items([item])
op.mesh_set([(0,0,0), (1,0,0), (0,1,0)], [[0,1,2]], item=item)
link.run(op, "create", file=str(root / "Prop.lwo"))
literal = op.tag(item, link.TAG)
before = op.history()
op.set_tag(item, link.TAG, literal)
assert op.tag(item, link.TAG) == literal
assert op.history() == before
""")
