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

    def query(self, command, item=None, **args):
        if command == "operandi.tool.ready":
            assert item is None and not args
            return not self.live_tool
        return super().query(command, item)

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

    def panel_choices(self, panel, key, names):
        self.status[panel, key + ".choices"] = names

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

        proof = patch.object(open_layout, "_wait_for_file", side_effect=self.attest)
        self.proof = proof.start()
        self.addCleanup(proof.stop)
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

    def live(self, action, window=0):
        with patch.dict(sys.modules, {"operandi": self.host}), contextlib.redirect_stdout(None):
            lwo_link.link(action=action, window=str(window))
        return self.host.status["lwo_link.live", "status"]

    def refuse(self, action, error, reason):
        before = self.host.history(), self.record().to_json()
        with self.assertRaisesRegex(error, reason):
            self.press(action)
        self.assertRegex(self.host.status["lwo_link.transfer", "status"], reason)
        self.assertEqual(before, (self.host.history(), self.record().to_json()))

    def invite(self, key=None, record=None, target="10000000", session=None):
        key = key or self.key
        record = record or self.record()
        card = self.wire.invite(key, record.shot, record.object, target, str(self.shot), session or key)
        entry = self.wire.path(key, "listen")
        if os.path.lexists(entry):
            os.remove(entry)
        self.wire.message(entry, card)
        return entry

    def pending(self):
        return self.wire.path(self.record().token, "pending")

    def respond(self, *, corrupt_hash=False, status="updated", active_card=True, session=None):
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
                self.invite(record=object_link.Link(object=model, shot=scene_path), session=session)
            reply.update(model_sha=wire.digest(b"wrong" if corrupt_hash else data),
                         shot_sha=wire.digest(scene))
        else:
            reply["reason"] = "Layout refused the prop"
        wire.message(wire.path(ticket, "reply"), reply)

    def attest(self, path, status="current", scene=None):
        questions = list(self.inbox.glob("*.probe"))
        self.assertEqual(len(questions), 1)
        question = self.wire.load(questions[0])
        self.assertEqual(path, self.wire.path(question["ticket"], "checked"))
        self.wire.message(path, dict(version=1, key=question["invite"]["key"],
                                     ticket=question["ticket"], status=status, live_scene=scene,
                                     reason="Layout prop diverged"))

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

    def show(self):
        with patch.dict(sys.modules, {"operandi": self.host}), patch.object(sys, "platform", "darwin"), \
                patch.object(self.host, "run", create=True) as command:
            lwo_link.show()
            command.assert_called_once_with("layout.window hash:kit.lwo_link.live open:true")
        return self.host.status[open_layout.LIVE, "status"]

    def test_menu_checks_one_prop_before_the_first_manual_update(self):
        self.invite()
        before = self.host.history(), self.record().to_json()
        for _ in range(2):
            status = self.show()
            self.assertIn("10000000", status)
            self.assertIn(str(self.model), status)
            self.assertIn(str(self.shot), status)
            self.assertIn("Update Layout", status)
        self.assertEqual(before, (self.host.history(), self.record().to_json()))
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.assertFalse(list(self.root.glob("*-op-*")))
        self.assertFalse(self.proof.called)
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond()):
            self.assertIn("Updated", self.live("openSend"))
            self.assertIn(self.record().object, self.show())
            self.move_point(4.)
            self.assertIn("Updated", self.live("openSend"))
        self.host.undo()
        self.assertIn("Restore it with Redo", self.show())

    def test_first_visit_guides_without_selecting_or_writing(self):
        self.host.selected = []
        self.assertIn("Select exactly one", self.show())
        self.assertEqual(self.host.selected, [])
        self.host.selected = [self.host.add(copy.deepcopy(PLAIN))]
        with patch.object(lwo_link.direct_send, "run", return_value="Copy Layout Setup") as send:
            self.assertIn("Copy Layout Setup", self.show())
            send.assert_called_once_with(self.host, "directSend", launch=lwo_link.layout_setup.launch)
        self.host.selected = [self.item]
        self.assertIn("Operandi Connect", self.show())
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.assertFalse(open_layout._connected)

    def test_opening_palette_never_chooses_another_window(self):
        self.invite()
        self.assertIn("Connected", self.show())
        other = self.wire.new_id()
        self.invite(key=other)
        self.assertIn("windows changed", self.show())
        self.assertEqual(self.host.status[open_layout.LIVE, "window"], 0)
        with self.assertRaisesRegex(object_link.LinkError, "windows changed"):
            self.live("openSend")
        os.remove(self.wire.path(self.key, "listen"))
        self.assertIn("windows changed", self.show())
        with self.assertRaisesRegex(object_link.LinkError, "windows changed"):
            self.live("openSend")
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.assertIn("Connected", self.live("openPair"))

    def test_menu_requires_explicit_choice_and_remembers_reviewed_window(self):
        self.invite()
        self.invite(key=self.wire.new_id())
        self.assertIn("Multiple Layout sessions", self.show())
        choices = self.host.status[open_layout.LIVE, "window.choices"]
        chosen = choices.index(self.key[:8].upper() + "  Scene.lws")
        with self.assertRaisesRegex(object_link.LinkError, "Check Connection"):
            self.live("openSend", chosen)
        self.assertIn("Connected", self.live("openPair", chosen))
        self.assertIn("Connected", self.show())
        self.assertEqual(self.host.status[open_layout.LIVE, "window"], chosen)

    def test_palette_does_not_check_a_late_receipt_or_approve_reconnect(self):
        self.invite()
        self.show()
        with patch.object(open_layout, "_wait"):
            with self.assertRaisesRegex(object_link.LinkError, "unconfirmed"):
                self.live("openSend")
        self.respond(session=self.wire.new_id())
        before = self.host.history(), self.record().to_json(), Path(self.pending()).read_bytes()
        self.assertIn("Check Last Update", self.show())
        self.assertFalse(self.proof.called)
        self.assertFalse(open_layout._reviewed)
        self.assertEqual(before, (self.host.history(), self.record().to_json(),
                                  Path(self.pending()).read_bytes()))
        with self.assertRaisesRegex(object_link.LinkError, "window changed"):
            self.live("openConfirm")
        self.assertIn("Check Layout window", self.live("openPair"))
        self.assertIn("Check Last Update", self.show())
        self.assertIn("Updated", self.live("openConfirm"))
        self.assertIn("Up to date", self.live("openSend"))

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

    def test_dedicated_palette_routes_to_checked_window_only(self):
        self.invite()
        other = self.wire.new_id()
        self.invite(key=other)
        with self.assertRaisesRegex(object_link.LinkError, "Multiple Layout sessions"):
            self.live("openPair")
        choices = self.host.status[open_layout.LIVE, "window.choices"]
        self.assertEqual(choices[0], open_layout.CHOOSE)
        self.assertEqual(self.host.status[open_layout.LIVE, "window"], 0)
        chosen = choices.index(self.key[:8].upper() + "  Scene.lws")
        with self.assertRaisesRegex(object_link.LinkError, "Check Connection"):
            self.live("openSend", chosen)
        self.assertIn(str(self.shot), self.live("openPair", chosen))
        self.assertEqual(self.host.status[open_layout.LIVE, "window"], chosen)
        with self.assertRaisesRegex(object_link.LinkError, "Check Connection"):
            self.live("openSend", 3 - chosen)
        self.assertFalse(os.path.lexists(self.pending()))
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond()):
            self.assertIn("Updated the open Layout prop", self.live("openSend", chosen))
            self.move_point(4.)
            self.assertIn("Updated the open Layout prop", self.live("openSend", chosen))
        self.assertFalse(os.path.lexists(self.wire.path(other, "request")))

    def test_disappearing_choice_cannot_select_a_different_session(self):
        old = self.invite()
        self.invite(key=self.wire.new_id())
        with self.assertRaisesRegex(object_link.LinkError, "Multiple Layout sessions"):
            self.live("openPair")
        choices = self.host.status[open_layout.LIVE, "window.choices"]
        chosen = choices.index(self.key[:8].upper() + "  Scene.lws")
        os.remove(old)
        with self.assertRaisesRegex(object_link.LinkError, "chosen Layout window changed"):
            self.live("openPair", chosen)
        with self.assertRaisesRegex(object_link.LinkError, "Check Connection"):
            self.live("openSend")
        self.assertFalse(list(self.inbox.glob("*.request")))

    def test_new_window_requires_review_and_duplicate_codes_refuse(self):
        self.invite()
        self.live("openPair")
        self.assertEqual(self.host.status[open_layout.LIVE, "window.choices"],
                         [self.key[:8].upper() + "  Scene.lws"])
        second = self.wire.new_id()
        self.invite(key=second)
        with self.assertRaisesRegex(object_link.LinkError, "windows changed"):
            self.live("openSend")
        with self.assertRaisesRegex(object_link.LinkError, "Multiple Layout sessions"):
            self.live("openPair")
        self.invite(key=second, session=self.key[:8] + second[8:])
        with self.assertRaisesRegex(object_link.LinkError, "codes overlap"):
            self.live("openPair")
        self.assertFalse(list(self.inbox.glob("*.request")))

    def test_late_receipt_does_not_authorize_a_reopened_window(self):
        self.invite()
        self.live("openPair")
        with patch.object(open_layout, "_wait"):
            with self.assertRaisesRegex(object_link.LinkError, "unconfirmed"):
                self.live("openSend")
        self.respond(session=self.wire.new_id())
        previous = self.host.history(), self.record().to_json()
        with self.assertRaisesRegex(object_link.LinkError, "window changed"):
            self.live("openConfirm")
        self.assertTrue(os.path.lexists(self.pending()))
        self.assertIn("Check Layout window", self.live("openPair"))
        self.assertEqual(previous, (self.host.history(), self.record().to_json()))
        self.assertIn("Updated the open", self.live("openConfirm"))
        self.assertEqual(self.proof.call_count, 2)
        self.assertFalse(os.path.lexists(self.pending()))

    def test_reconnect_with_an_older_saved_shot_requires_matching_live_snapshot(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        ticket = self.wire.load(self.pending())["ticket"]
        self.respond(active_card=False)
        new_model = self.wire.sibling(str(self.model), ticket, "lwo")
        new_shot = self.wire.sibling(str(self.shot), ticket, "lws")
        self.invite(record=object_link.Link(object=new_model, shot=str(self.shot)),
                    session=self.wire.new_id())
        self.refuse("openConfirm", object_link.LinkError, "window changed")
        self.refuse("openPair", object_link.LinkError, "files changed")
        digest = self.wire.digest(self.wire.read(new_shot))
        self.proof.side_effect = lambda path: self.attest(path, scene=digest)
        self.assertIn("Check Layout window", self.press("openPair"))
        self.proof.side_effect = lambda path: self.attest(path, scene="wrong")
        self.refuse("openConfirm", object_link.LinkError, "files changed")
        self.proof.side_effect = lambda path: self.attest(path, scene=digest)
        self.assertIn("Updated the open", self.press("openConfirm"))
        self.assertEqual(self.record().shot, new_shot)
        self.assertIn("Up to date", self.press("openSend"))
        self.assertEqual(self.shot.read_bytes(), self.original_scene)

    def test_legacy_host_refuses_other_link_before_submission(self):
        from dataclasses import replace
        self.paired()
        plan = open_layout.open_model.prepare(self.host, self.record().ids)
        plan = replace(plan, following=(self.record(),))
        with patch.object(open_layout.open_model, "prepare", return_value=plan):
            self.refuse("openSend", object_link.LinkError, "several linked meshes")
        self.assertFalse(os.path.lexists(self.pending()))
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
        with patch.object(open_layout.open_model, "prepare", wraps=open_layout.open_model.prepare) as prepare:
            self.refuse("openSend", object_link.LinkError, "active tool")
            prepare.assert_not_called()
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.assertFalse(os.path.lexists(self.pending()))

    def test_edit_during_update_preparation_never_submits(self):
        self.paired()
        original = self.record().to_json()
        prepare = open_layout.open_model.prepare

        def prepare_with_edit(*args, **kwargs):
            plan = prepare(*args, **kwargs)
            self.host.mark += 1
            return plan

        with patch.object(open_layout.open_model, "prepare", side_effect=prepare_with_edit):
            with self.assertRaisesRegex(object_link.LinkError, "document changed while checking"):
                self.press("openSend")
        self.assertEqual(self.record().to_json(), original)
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
                self.host.live_tool = True
                self.refuse("openSend", object_link.LinkError, "active tool")
                self.host.live_tool = False
                self.assertIn("Up to date", self.press("openSend"))
            self.assertEqual(self.host.mark, mark + 1)
            self.move_point(3.)
            self.assertIn("Updated the open Layout prop", self.press("openSend"))
        second = self.record()
        self.assertEqual(second.revision, first.revision + 1)
        self.assertEqual(self.host.mark, mark + 2)
        self.host.undo()
        self.assertEqual(self.record().to_json(), first.to_json())
        self.refuse("openSend", object_link.LinkError, "Restore it with Redo")
        self.assertTrue(Path(second.object).is_file())
        self.assertTrue(Path(second.shot).is_file())

    def test_waiting_for_layout_never_shows_the_previous_success(self):
        self.invite()
        self.live("openPair")

        def during_wait(path):
            status = self.host.status[open_layout.LIVE, "status"]
            self.assertIn("Wait for confirmation before saving", status)
            self.assertNotIn("Updated the open", status)
            self.respond()

        with patch.object(open_layout, "_wait", side_effect=during_wait):
            self.assertIn("Updated the open", self.live("openSend"))
            self.move_point(3.)
            self.assertIn("Updated the open", self.live("openSend"))
            self.assertIn("Reverted", self.live("openRevert"))

    def test_pending_reply_cannot_overwrite_new_ownership(self):
        self.paired()
        original = self.record()
        changed = self.record()
        changed.advance(["geometry"])
        changed.channel_state["geometry"]["owner"] = "layout"

        def during_wait(path):
            self.respond()
            object_link.save(self.host, changed)

        with patch.object(open_layout, "_wait", side_effect=during_wait):
            with self.assertRaisesRegex(object_link.LinkError, "links changed"):
                self.press("openSend")
        self.assertEqual(self.record().to_json(), changed.to_json())
        self.assertTrue(os.path.lexists(self.pending()))
        self.host.undo()
        self.assertEqual(self.record().to_json(), original.to_json())
        self.assertIn("Updated", self.press("openConfirm"))

    def test_tool_started_during_wait_defers_publication(self):
        self.paired()

        def during_wait(path):
            self.respond()
            self.host.live_tool = True

        with patch.object(open_layout, "_wait", side_effect=during_wait):
            self.refuse("openSend", object_link.LinkError, "active tool")
        self.host.live_tool = False
        self.assertIn("Updated", self.press("openConfirm"))

    def test_old_cleanup_preserves_newer_pending_and_request(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        old = self.wire.load(self.pending())
        self.press("openCancel")
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        current = self.wire.load(self.pending())
        open_layout._cleanup(self.pending(), old)
        self.assertEqual(self.wire.load(self.pending()), current)
        self.assertEqual(self.wire.load(self.wire.path(self.key, "request")), current)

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
        self.refuse("openConfirm", object_link.LinkError, "Source changed during transfer")
        self.assertTrue(os.path.lexists(self.pending()))
        self.shot.write_bytes(self.original_scene)
        self.assertIn("Updated", self.press("openConfirm"))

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

    def test_live_divergence_prevents_confirmation_and_false_no_op(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.respond()
        self.proof.side_effect = lambda path: self.attest(path, "refused")
        self.refuse("openConfirm", object_link.LinkError, "prop diverged")
        self.assertTrue(os.path.lexists(self.pending()))
        self.proof.side_effect = self.attest
        self.assertIn("Updated the open", self.press("openConfirm"))
        self.proof.side_effect = lambda path: self.attest(path, "refused")
        self.refuse("openSend", object_link.LinkError, "prop diverged")
        self.assertFalse(list(self.inbox.glob("*.request")))
        self.assertFalse(list(self.inbox.glob("*.probe")))

    def test_missing_or_wrong_live_proof_cannot_confirm(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        self.respond()
        self.proof.side_effect = lambda path: None
        self.refuse("openConfirm", object_link.LinkError, "did not verify")
        self.proof.side_effect = lambda path: self.wire.message(
            path, dict(version=1, ticket=self.wire.new_id(), key=self.key, status="current"))
        self.refuse("openConfirm", object_link.LinkError, "different verification")
        self.assertTrue(os.path.lexists(self.pending()))
        self.assertFalse(list(self.inbox.glob("*.probe")))

    def test_missing_successor_keeps_request_pending_even_with_immediate_reply(self):
        self.paired()
        with patch.object(open_layout, "_wait", side_effect=lambda path: self.respond(active_card=False)):
            self.refuse("openSend", object_link.LinkError, "No active match")
        self.assertTrue(os.path.lexists(self.pending()))

    def test_interrupted_claim_requires_fresh_original_and_exclusive_proof(self):
        self.paired()
        with patch.object(open_layout, "_wait"):
            self.refuse("openSend", object_link.LinkError, "unconfirmed")
        wire = self.wire
        request = wire.load(self.pending())
        ticket = request["ticket"]
        wire.message(wire.path(ticket, "claimed"), dict(version=1, ticket=ticket))
        self.assertIn("may have started", self.press("openCancel"))
        os.remove(wire.path(self.key, "listen"))
        before = self.host.history(), self.record().to_json()
        with patch.object(wire, "EXPIRY", -1):
            self.invite()
            self.refuse("openCancel", object_link.LinkError, "unchanged original")
            self.invite(session=wire.new_id())
            with wire.hold_claim(ticket):
                self.refuse("openCancel", object_link.LinkError, "may still be applying")
            self.proof.side_effect = lambda path: self.attest(path, "refused")
            self.refuse("openCancel", object_link.LinkError, "prop diverged")
            self.proof.side_effect = self.attest
            self.assertIn("Original Layout prop verified", self.press("openCancel"))
        self.assertFalse(os.path.lexists(self.pending()))
        self.assertTrue(os.path.lexists(wire.path(ticket, "claimed")))
        self.assertEqual(before, (self.host.history(), self.record().to_json()))
        self.refuse("openSend", object_link.LinkError, "Check Connection")

    def test_open_send_cannot_advance_a_follower_with_a_pending_update(self):
        from dataclasses import replace
        self.paired()
        other = object_link.Link(ids=[99])
        self.wire.message(self.wire.path(other.token, "pending"), dict(version=1))
        plan = open_layout.open_model.prepare(self.host, self.record().ids)
        with patch.object(open_layout.open_model, "prepare", return_value=replace(plan, following=(other,))), \
                patch.object(open_layout.revisions, "require_atomic_tags"):
            self.refuse("openSend", object_link.LinkError, "Another linked model")
        self.assertFalse(os.path.lexists(self.pending()))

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
