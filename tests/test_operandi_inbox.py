"""Exercise one Layout listener using a private temporary inbox."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_operandi_apply import FakeLayout, _CAMERA, _PROP, _TARGET
from test_live_mesh import _POINTS, _prop
import operandi_inbox
import operandi_wire as wire


_TICKET = "a" * 32


class _Pulse:
    def __init__(self, callback):
        self.callback = callback
        self.stopped = False

    def stop(self):
        self.stopped = True


class _Layout(FakeLayout):
    LWEVNT_NOTIFY_SCENE_CLEAR_STARTING = 1
    LWEVNT_NOTIFY_SCENE_LOAD_STARTING = 2
    LWEVNT_NOTIFY_ITEM_REMOVING = 3
    LWEVNT_NOTIFY_ITEM_ADDED = 4
    LWEVNT_NOTIFY_RENDER_STARTING = 5
    loadInProgress = False


class InboxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        inbox = root / "Inbox"
        inbox.mkdir(mode=0o700)
        for replacement in (patch.object(wire, "inbox", return_value=str(inbox)),
                            patch.object(operandi_inbox.pulse, "start", side_effect=_Pulse)):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.model = root / "Original Prop.lwo"
        self.shot = root / "Open Shot.lws"
        self.model.write_bytes(_prop())
        self.lw = _Layout(self.shot, self.model)
        self.shot.write_bytes(self.lw.scene_copy())
        self.listener = operandi_inbox.Listener(self.lw)
        self.addCleanup(self.listener.stop)
        self.staged = _prop(points=_POINTS[:-1] + ((0, 2, 0),))

    def connect(self):
        self.lw.chosen = [_PROP]
        self.assertEqual(self.listener.connect(), (str(self.shot), str(self.model)))
        # The linked target stays fixed when the artist resumes camera work.
        self.lw.chosen = [_CAMERA]
        return dict(self.listener.card)

    def send(self, card, ticket=_TICKET, sent=None):
        if not os.path.exists(wire.path(ticket, "model")):
            wire.publish(wire.path(ticket, "model"), self.staged)
        request = dict(version=wire.VERSION, invite=card, ticket=ticket,
                       sha=wire.digest(self.staged), sent=time.time() if sent is None else sent)
        wire.message(self.listener.request, request)
        return request

    def reply(self, ticket=_TICKET):
        return wire.load(wire.path(ticket, "reply"))

    def swaps(self):
        return [argument for action, argument in self.lw.calls if action == "ReplaceWithObject"]

    def test_handshake_refreshes_offer_and_returns_verified_revision_hashes(self):
        card = self.connect()
        key = card["key"]
        self.assertEqual(list(wire.matches(str(self.shot), str(self.model), _TARGET)), [card])
        self.assertEqual(list(wire.matches(str(self.shot), str(self.model), "10000001")), [])
        self.send(card)
        self.assertTrue(self.listener.pulse.callback())
        answer = self.reply()
        self.assertEqual((answer["status"], answer["key"], answer["ticket"]), ("updated", key, _TICKET))
        model = wire.sibling(str(self.model), _TICKET, "lwo")
        shot = wire.sibling(str(self.shot), _TICKET, "lws")
        self.assertEqual(answer["model_sha"], wire.digest(wire.read(model)))
        self.assertEqual(answer["shot_sha"], wire.digest(wire.read(shot)))
        self.assertEqual(self.swaps(), [model])
        self.assertFalse(Path(wire.path(key, "listen")).exists())
        self.assertNotEqual(self.listener.card["key"], key)
        self.assertEqual(self.listener.card["session"], card["session"])
        self.assertEqual(list(wire.matches(shot, model, _TARGET)), [self.listener.card])
        self.assertEqual(self.lw.chosen, [_CAMERA])

    def test_stale_advertisement_is_ignored_until_the_listener_refreshes_it(self):
        card = self.connect()
        expired = time.time() - wire.STALE - 2
        os.utime(self.listener.ad, (expired, expired))
        self.assertEqual(list(wire.matches(str(self.shot), str(self.model), _TARGET)), [])
        self.assertTrue(self.listener.tick())
        self.assertEqual(list(wire.matches(str(self.shot), str(self.model), _TARGET)), [card])

    def test_expired_request_is_refused_and_the_same_link_gets_a_new_offer(self):
        card = self.connect()
        self.send(card, sent=time.time() - wire.EXPIRY - 2)
        self.assertTrue(self.listener.tick())
        answer = self.reply()
        self.assertEqual(answer["status"], "refused")
        self.assertIn("expired", answer["reason"])
        self.assertNotEqual(self.listener.card["key"], card["key"])
        self.assertEqual(self.swaps(), [])
        self.assertEqual(self.lw.calls, [])

    def test_wrong_target_request_never_touches_layout(self):
        card = self.connect()
        card["target"] = "10000001"
        self.send(card)
        self.assertTrue(self.listener.tick())
        self.assertEqual(self.reply()["status"], "refused")
        self.assertEqual(self.lw.calls, [])

    def test_changed_object_path_does_not_update_the_armed_item(self):
        card = self.connect()
        other = self.model.with_name("Another Prop.lwo")
        other.write_bytes(wire.read(str(self.model)))
        self.lw.paths[_PROP] = str(other)
        self.send(card)
        self.assertTrue(self.listener.tick())
        self.assertEqual(self.reply()["status"], "refused")
        self.assertEqual(self.lw.calls, [])

    def test_modified_staging_bytes_are_refused_before_snapshot(self):
        self.send(self.connect())
        Path(wire.path(_TICKET, "model")).write_bytes(_prop())
        self.assertTrue(self.listener.tick())
        self.assertIn("staged update changed", self.reply()["reason"])
        self.assertEqual(self.lw.calls, [])

    def test_new_session_requires_rearming_even_for_the_same_shot_path(self):
        old = self.connect()
        self.send(old)
        self.listener.notice(self.lw.LWEVNT_NOTIFY_SCENE_LOAD_STARTING)
        self.assertFalse(self.listener.tick())
        self.assertEqual(self.lw.calls, [])
        self.assertFalse(Path(wire.path(old["key"], "listen")).exists())
        fresh = self.connect()
        self.assertNotEqual(fresh["key"], old["key"])
        self.assertNotEqual(fresh["session"], old["session"])
        self.assertTrue(self.listener.tick())
        self.assertEqual(self.lw.calls, [])
        self.send(old)
        self.assertTrue(self.listener.tick())
        self.assertEqual(self.reply()["status"], "refused")
        self.assertEqual(self.lw.calls, [])

    def test_replaying_a_claimed_ticket_cannot_replace_the_object_again(self):
        self.send(self.connect())
        self.assertTrue(self.listener.tick())
        claimed = wire.load(wire.path(_TICKET, "claimed"))
        self.assertEqual(claimed["ticket"], _TICKET)
        original = self.reply()
        self.send(self.listener.card)
        self.assertFalse(self.listener.tick())
        self.assertEqual(self.reply(), original)
        self.assertEqual(len(self.swaps()), 1)

    def test_cancellation_after_snapshot_blocks_replace_and_restores_selection(self):
        self.send(self.connect())
        command = self.lw.command

        def cancel_during_snapshot(line):
            result = command(line)
            if line.startswith("SaveObjectCopy "):
                wire.message(wire.path(_TICKET, "cancel"), dict(version=wire.VERSION))
            return result

        with patch.object(self.lw, "command", side_effect=cancel_during_snapshot):
            self.assertTrue(self.listener.tick())
        self.assertEqual(self.reply()["status"], "refused")
        self.assertTrue(self.lw.calls)
        self.assertEqual(self.swaps(), [])
        self.assertEqual(self.lw.chosen, [_CAMERA])

    def test_incorrect_layout_readback_reports_recovery_and_closes_the_offer(self):
        self.send(self.connect())
        self.lw.corrupt_mesh = True
        self.assertFalse(self.listener.tick())
        answer = self.reply()
        self.assertEqual(answer["status"], "recovery")
        self.assertIn("Previous shape restored", answer["reason"])
        self.assertEqual(len(self.swaps()), 2)
        self.assertTrue(Path(self.swaps()[-1]).is_file())
        self.assertFalse(self.listener.active)

    def interrupt(self, action, interrupt):
        self.send(self.connect())
        command = self.lw.command

        def replace_scene(line):
            result = command(line)
            if line.startswith(action + " "):
                interrupt()
            return result

        with patch.object(self.lw, "command", side_effect=replace_scene):
            self.assertFalse(self.listener.tick())
        self.assertEqual(self.reply()["status"], "recovery")
        self.assertEqual(self.lw.calls[-1][0], action)
        self.assertEqual(len(self.swaps()), int(action == "ReplaceWithObject"))

    def test_reload_same_shot_during_swap_prevents_any_recovery_commands(self):
        self.interrupt("ReplaceWithObject", lambda: self.listener.notice(
            self.lw.LWEVNT_NOTIFY_SCENE_LOAD_STARTING))

    def test_reused_item_in_another_shot_is_never_touched(self):
        other = self.shot.with_name("Another.lws")
        other.write_bytes(self.shot.read_bytes())
        self.interrupt("ReplaceWithObject", lambda: setattr(self.lw, "filename", str(other)))

    def test_new_item_path_after_select_never_gets_a_replacement(self):
        other = self.model.with_name("Another.lwo")
        other.write_bytes(self.model.read_bytes())
        self.interrupt("SelectItem", lambda: self.lw.paths.update({_PROP: str(other)}))

    def test_missing_ack_preserves_claim_and_recovery_pair_after_verified_swap(self):
        self.send(self.connect())
        publish = wire.message

        def fail_reply(path, record):
            if path.endswith(".reply"):
                raise OSError("simulated lost acknowledgment")
            return publish(path, record)

        with patch.object(wire, "message", side_effect=fail_reply):
            self.assertTrue(self.listener.tick())
        self.assertEqual(len(self.swaps()), 1)
        self.assertFalse(Path(wire.path(_TICKET, "reply")).exists())
        self.assertTrue(Path(wire.path(_TICKET, "claimed")).is_file())
        after = wire.sibling(str(self.shot), _TICKET, "lws")
        self.assertTrue(Path(after).is_file())
        self.assertTrue(Path(after[:-4] + "-before.lws").is_file())
        self.assertTrue(self.listener.active)
        self.assertEqual(wire.load(wire.path(_TICKET, "verified"))["status"], "updated")
        self.assertEqual(self.probe()["status"], "current")
        self.assertEqual(len(self.swaps()), 1)

    def probe(self, card=None):
        ticket = wire.new_id()
        request = dict(version=1, ticket=ticket, sent=time.time(), invite=card or self.listener.card)
        wire.message(self.listener.probe, request)
        self.assertTrue(self.listener.tick())
        count = len(self.lw.calls)
        self.assertTrue(self.listener.tick())
        self.assertEqual(len(self.lw.calls), count)
        os.unlink(self.listener.probe)
        report = wire.load(wire.path(ticket, "checked"))
        self.assertEqual((report["ticket"], report["key"]), (ticket, self.listener.card["key"]))
        return report

    def test_nonce_checks_the_live_mesh_and_keeps_its_shader_and_camera_edits(self):
        self.connect()
        before = self.lw.scene_copy(), self.lw.mesh, self.lw.undo_history[:]
        self.assertEqual(self.probe()["status"], "current")
        self.assertEqual(before, (self.lw.scene_copy(), self.lw.mesh, self.lw.undo_history))
        self.lw.mesh = self.staged
        self.assertEqual(self.probe()["status"], "refused")
        self.assertEqual(self.swaps(), [])
        self.assertEqual(self.lw.chosen, [_CAMERA])

    def test_probe_rejects_undo_to_previous_object_and_stale_session(self):
        card = self.connect()
        self.send(card)
        self.assertTrue(self.listener.tick())
        self.assertEqual(self.probe(card)["status"], "refused")
        self.lw.paths[_PROP] = str(self.model)
        self.assertEqual(self.probe()["status"], "refused")
        self.assertEqual(len(self.swaps()), 1)
