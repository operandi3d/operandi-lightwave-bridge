"""Direct Send to Layout, using actual authenticated files and a fake host."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch, Mock

from host_recipe import HOST, run_recipe
from test_open_model import ModelHost
from test_revisions import PLAIN
from lwo_link import direct_send as direct, layers, object_link as link, open_layout, open_model, shot
from lwo_link.lwo3 import LinkError


class DirectHost(ModelHost):
    class CommandError(Exception):
        pass

    def __init__(self):
        super().__init__()
        self.active = False
        self.translation = [0., 0., 0.]
        self.rotation = [0., 0., 0.]
        self.scale = [1., 1., 1.]
        self.shear = [0., 0., 0.]
        self.evaluated_world = None
        self.choices = []

    def tag(self, item, kind):
        return self.tags[item].get(kind, "")

    def items(self):
        return [dict(entry, name="Test Prop", parent=None) for entry in super().items()]

    def anim_get(self, item):
        return dict(rig=[], joint=False, channels={},
                    transform=dict(translation=self.translation[:], rotation=self.rotation[:],
                                   scale=self.scale[:], shear=self.shear[:]),
                    pivot=dict(position=[0., 0., 0.], rotation=[0., 0., 0.]))

    def scene_snapshot(self, matrices=None, transforms=False):
        if transforms:
            matrix = direct.direct_placement._native_matrix(self.translation, self.rotation, self.scale, {})
            world = self.evaluated_world or [list(row) for row in zip(*matrix)]
            return {"meshes": [dict(id=entry["id"], world=world) for entry in self.items()]}
        return super().scene_snapshot(matrices)

    def export_file(self, path, format=None, items=None, local=False):
        notes = super().export_file(path, format, items, local=True)
        if not local and any(self.translation):
            x, y, z = self.translation
            pivot = struct.pack(">3f", x, y, -z)
            model = Path(path)
            model.write_bytes(layers.place(model.read_bytes(), [pivot]))
        return notes

    def query(self, command, item=None, **args):
        if command == "operandi.tool.ready":
            assert item is None and not args
            return not self.active
        return super().query(command, item)

    def panel_choices(self, panel, field, choices):
        self.choices = choices

    def panel_set(self, panel, field, index):
        assert 0 <= index < len(self.choices)


class DirectClientTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.host = DirectHost()
        self.item = self.host.add(PLAIN)
        self.host.selected = [self.item]
        self.wire = direct.direct_wire
        self.patch(self.wire.wire, "inbox", return_value=str(self.root))
        self.patch(open_layout.wire, "inbox", return_value=str(self.root))
        open_layout.cancel()
        self.addCleanup(open_layout.cancel)
        self.patch(direct.sys, "platform", "darwin")
        self.patch(direct.layout_setup, "layout_processes", return_value=set())
        self.patch(open_layout, "adopt_direct", return_value="Connected")
        self.wire.initialize()
        self.wire.mark_enabled()
        direct.cancel()
        self.addCleanup(direct.cancel)
        self.session = self.wire.wire.new_id()
        self.generation = self.wire.wire.new_id()

    def patch(self, obj, name, *args, **kwargs):
        patcher = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def offer(self, scene="Untitled", session=None, generation=None, scene_import=True, abandon_empty=False):
        return self.wire.advertise(session or self.session, generation or self.generation, scene,
                                   scene_import=scene_import, abandon_empty=abandon_empty)

    def verified(self, request):
        path = Path(self.wire.ticket_dir(request["ticket"]))
        source = self.wire.source_scene(request)
        if source is None:
            shot = b"LWSC\n8\nLoadObjectLayer 1 10000001 model.lwo\nObjectMotion\n"
        else:
            shot = source.replace(b"LoadObjectLayer 1 10000000 ", b"LoadObjectLayer 1 10000001 ", 1)
            shot = shot.replace(b"PivotPosition 0 0 0\n", b"PivotPosition 0 0 0\nPivotRotation 0 0 0\n", 1)
        (path / "verified.lws").write_bytes(shot)
        return dict(target="10000001", model_sha=request["sha"], shot_sha=self.wire.wire.digest(shot))

    def receive(self, request, status="added", lost=False):
        offer = self.wire.offers()[0]
        if request["action"] == "check":
            found, original = self.wire.receive_check(offer)
            fields = self.verified(original)
            status = "confirmed"
        else:
            found, data = self.wire.receive(offer)
            self.assertEqual(data, direct._prepare(self.host).data)
            fields = self.verified(request)
        self.assertEqual(found, request)
        with self.wire.claim(request):
            if not lost:
                return self.wire.reply(request, status, **fields)
        return None

    def send(self, **kwargs):
        return direct.run(self.host, "directSend", **kwargs)

    def record(self):
        return link.Link.from_json(self.host.tags[self.item][link.TAG])

    def test_one_click_sends_and_records_exact_verified_item(self):
        self.offer()
        self.patch(direct, "_wait", side_effect=self.receive)
        result = self.send()
        self.assertIn("Sent Test Prop to Untitled", result)
        record = self.record()
        self.assertEqual(record.targets, ["10000001:1"])
        self.assertEqual(self.wire.pending_requests(), [])
        self.assertEqual(Path(record.object).name, "model.lwo")
        self.assertTrue(Path(record.shot).is_file())
        self.assertFalse(direct.selected_is_new(self.host))
        open_layout.adopt_direct.assert_called_once()
        # Native Undo removes the tag; a click must not create a duplicate.
        self.host.tags[self.item].clear()
        with self.assertRaisesRegex(LinkError, "already been sent"):
            self.send()
        self.host.meshes[self.item]["points"][0] = (-1., 0., 0.)
        with self.assertRaisesRegex(LinkError, "already been sent"):
            self.send()

    def test_panel_failure_after_verified_commit_keeps_successful_link(self):
        self.offer()
        self.patch(direct, "_wait", side_effect=self.receive)
        open_layout.adopt_direct.side_effect = self.host.CommandError("No panel in the headless editor")
        self.assertIn("Sent Test Prop", self.send())
        self.assertEqual(self.record().targets, ["10000001:1"])
        self.assertFalse(self.wire.pending_requests())

    def test_readiness_accepts_exact_boolean_and_fails_closed_on_unsupported_query(self):
        self.offer()
        launch = Mock()
        original_query = self.host.query

        def answer(value):
            def query(command, *args, **kwargs):
                if command == "operandi.tool.ready":
                    if isinstance(value, Exception):
                        raise value
                    return value
                return original_query(command, *args, **kwargs)
            return query

        for invalid in (None, 1, "true", {"ready": True}, self.host.CommandError("Unknown query")):
            with self.subTest(invalid=invalid), patch.object(self.host, "query", side_effect=answer(invalid)):
                with self.assertRaisesRegex(LinkError, "compatible host"):
                    self.send(launch=launch)
        with patch.object(self.host, "query", side_effect=answer(False)):
            with self.assertRaisesRegex(LinkError, "active tool"):
                self.send(launch=launch)
        launch.assert_not_called()
        self.assertFalse(self.wire.pending_requests())
        self.assertNotIn(link.TAG, self.host.tags[self.item])

    def test_cold_launch_unique_only_after_valid_selection(self):
        launch = Mock(side_effect=self.offer)
        self.patch(direct, "_wait", side_effect=self.receive)
        self.assertFalse(self.wire.offers())
        self.host.active = True
        with patch.object(self.host, "export_file", wraps=self.host.export_file) as export:
            with self.assertRaisesRegex(LinkError, "active tool"):
                self.send(launch=launch)
            export.assert_not_called()
        launch.assert_not_called()
        self.host.active = False
        self.assertIn("Sent Test Prop", self.send(window="0", launch=launch))
        launch.assert_called_once_with()

    def test_document_edit_during_export_never_launches_or_requests(self):
        launch = Mock(side_effect=self.offer)
        original_export = self.host.export_file
        mark = 0

        def history():
            return {"mark": mark, "undo": [], "redo": []}

        def export(*args, **kwargs):
            nonlocal mark
            notes = original_export(*args, **kwargs)
            mark += 1
            return notes

        with patch.object(self.host, "history", side_effect=history), \
                patch.object(self.host, "export_file", side_effect=export):
            with self.assertRaisesRegex(LinkError, "document changed while checking"):
                self.send(launch=launch)
        launch.assert_not_called()
        self.assertFalse(self.wire.pending_requests())
        self.assertNotIn(link.TAG, self.host.tags[self.item])

    def test_cold_launch_cannot_redirect_to_a_new_scene_generation(self):
        def launch():
            opened = self.offer("New Layout Scene")
            self.offer("Different scene", generation=self.wire.wire.new_id())
            return opened

        with self.assertRaisesRegex(LinkError, "clear destination"):
            self.send(launch=launch)
        self.assertFalse(self.wire.pending_requests())

    def test_ambiguous_window_stale_choice_and_no_more_launch(self):
        first = self.offer("First")
        other = self.offer("Second", session=self.wire.wire.new_id())
        launch = Mock()
        with self.assertRaisesRegex(LinkError, "Several Layout"):
            self.send(launch=launch)
        self.assertEqual(len(self.host.choices), 3)
        self.offer("Changed", generation=self.wire.wire.new_id())
        with self.assertRaisesRegex(LinkError, "changed"):
            self.send(window="1", launch=launch)
        launch.assert_not_called()
        self.assertEqual(self.wire.pending_requests(), [])
        with patch.object(self.wire, "offers", return_value=[]):
            with self.assertRaisesRegex(LinkError, "cannot be verified"):
                self.send(launch=launch)
        self.assertEqual({first["session"], other["session"]},
                         {card["session"] for card in self.wire.running_offers()})
        launch.assert_not_called()

    def test_unknown_running_layout_process_blocks_unique_offer(self):
        self.offer()
        direct.layout_setup.layout_processes.return_value = {123456}
        launch = Mock()
        with self.assertRaisesRegex(LinkError, "no verified companion"):
            self.send(launch=launch)
        launch.assert_not_called()
        self.assertEqual(self.wire.pending_requests(), [])

    def test_reply_loss_keeps_pending_and_blocks_retry_until_live_check(self):
        self.offer()
        self.patch(direct, "_wait", side_effect=lambda request: self.receive(request, lost=True))
        with self.assertRaisesRegex(LinkError, "unconfirmed"):
            self.send()
        self.assertNotIn(link.TAG, self.host.tags[self.item])
        self.assertEqual(len(self.wire.pending_requests()), 1)
        with self.assertRaisesRegex(LinkError, "unconfirmed"):
            self.send()
        with patch.object(direct, "_wait", side_effect=self.receive):
            self.assertIn("Sent Test Prop", direct.run(self.host, "directConfirm"))
        self.assertEqual(self.record().targets, ["10000001:1"])
        self.assertFalse(self.wire.pending_requests())
        self.host.tags[self.item].clear()
        with self.assertRaisesRegex(LinkError, "already been sent"):
            self.send()

    def test_lost_first_send_recovered_after_restart_only_after_explicit_choice(self):
        self.offer()
        self.patch(direct, "_wait", side_effect=lambda request: self.receive(request, lost=True))
        with self.assertRaisesRegex(LinkError, "unconfirmed"):
            self.send()
        original, = self.wire.pending_requests()
        self.wire.withdraw(self.session)
        resumed = self.offer("Reopened scene", session=self.wire.wire.new_id())
        self.assertIn("not expired", direct.preview(self.host))
        self.assertFalse(self.wire.pending_check(resumed))

        expiry = self.wire.wire.EXPIRY + 1
        with patch.object(self.wire.time, "time", return_value=original["sent"] + expiry):
            resumed = self.offer("Reopened scene", session=resumed["session"], generation=resumed["generation"])
            unrelated = self.offer("Other scene", session=self.wire.wire.new_id())
            with self.assertRaisesRegex(LinkError, "Check Destinations first"):
                direct.run(self.host, "directConfirm", "0")
            message = direct.preview(self.host)
            self.assertIn("Choose the intended scene", message)
            self.assertEqual(len(self.host.choices), 3)
            with self.assertRaisesRegex(LinkError, "Choose the intended"):
                direct.run(self.host, "directConfirm", "0")
            index = self.host.choices.index(direct._label(resumed))
            self.offer("Changed other scene", session=unrelated["session"], generation=self.wire.wire.new_id())
            with self.assertRaisesRegex(LinkError, "windows changed"):
                direct.run(self.host, "directConfirm", str(index))
            self.assertFalse(self.wire.pending_check(resumed))
            self.assertNotIn(link.TAG, self.host.tags[self.item])
            index = self.host.choices.index(direct._label(resumed))

            def confirmed(request):
                found, prior = self.wire.receive_check(resumed)
                self.assertEqual(found, request)
                self.assertEqual(prior, original)
                self.assertIs(found["reviewed"], True)
                folder = Path(self.wire.ticket_dir(original["ticket"]))
                verified = (folder / "verified.lws").read_bytes()
                with self.wire.claim(found):
                    return self.wire.reply(found, "confirmed", target="10000001",
                                           model_sha=original["sha"], shot_sha=self.wire.wire.digest(verified))

            with patch.object(direct, "_wait", side_effect=confirmed) as readback:
                result = direct.run(self.host, "directConfirm", str(index))
            self.assertIn("Sent Test Prop to Reopened scene", result)
            self.assertEqual(readback.call_count, 1)
            record = self.record()
            self.assertEqual(record.token, original["ticket"])
            self.assertEqual(record.targets, ["10000001:1"])
            host, accepted, session = open_layout.adopt_direct.call_args.args
            self.assertIs(host, self.host)
            self.assertEqual(accepted.to_json(), record.to_json())
            self.assertEqual(session, resumed["session"])
        self.assertFalse(self.wire.pending_requests())
        self.assertEqual(self.wire.completed_requests(), [original])

    def test_one_new_recovery_window_still_requires_check_destinations(self):
        self.offer()

        def missed(request):
            self.receive(request)
            return None

        self.patch(direct, "_wait", side_effect=missed)
        with self.assertRaisesRegex(LinkError, "unconfirmed"):
            self.send()
        original, = self.wire.pending_requests()
        self.wire.withdraw(self.session)
        resumed = self.offer("Saved As shot", session=self.wire.wire.new_id())
        with self.assertRaisesRegex(LinkError, "Check Destinations first"):
            direct.run(self.host, "directConfirm", "0")
        self.assertIn(direct._label(resumed), direct.run(self.host, "directPair"))
        self.assertFalse(self.wire.pending_check(resumed))
        self.assertEqual(self.host.choices, [direct._label(resumed)])
        self.assertEqual(self.wire.pending_requests(), [original])

    def failed_addition(self):
        old = self.offer("Failed shot")

        def failed(request):
            found, data = self.wire.receive(old)
            self.assertEqual(found, request)
            folder = Path(self.wire.ticket_dir(request["ticket"]))
            (folder / "before.lws").write_bytes(b"Recovery shot")
            with self.wire.claim(request):
                return self.wire.reply(request, "recovery",
                                       reason="An existing Layout item pose changed during addition")

        with patch.object(direct, "_wait", side_effect=failed):
            with self.assertRaisesRegex(LinkError, "pose changed"):
                self.send()
        original, = self.wire.pending_requests()
        self.wire.withdraw(old["session"])
        fresh = self.offer(session=self.wire.wire.new_id(), generation=self.wire.wire.new_id(),
                           abandon_empty=True)
        return original, fresh

    def blank_proof(self, fresh, original, *, empty=True):
        def prove(check):
            found, prior = self.wire.receive_abandon(fresh)
            self.assertEqual(found, check)
            self.assertEqual(prior, original)
            self.assertIs(check["acknowledged"], True)
            with self.wire.claim(check):
                self.wire.authorize(check, fresh)
                if empty:
                    return self.wire.reply(check, "empty", empty=True)
                return self.wire.reply(check, "refused", reason="Untitled scene contains objects")
        return prove

    def test_failed_first_send_releases_only_after_review_and_verified_blank_scene(self):
        original, fresh = self.failed_addition()
        folder = Path(self.wire.ticket_dir(original["ticket"]))
        evidence = {file.name: file.read_bytes() for file in folder.iterdir()}
        history = self.host.history()
        with self.assertRaisesRegex(LinkError, "pose changed"):
            direct.run(self.host, "directCancel")
        with self.assertRaisesRegex(LinkError, "pose changed"):
            self.send()
        self.assertIn("still running", direct.preview(self.host))
        self.assertEqual(self.wire.pending_requests(), [original])
        with patch.object(self.wire, "_process_dead", return_value=True):
            with patch.object(direct, "_wait") as wait:
                self.assertIn(direct._label(fresh), direct.run(self.host, "directAbandon", "0"))
                wait.assert_not_called()
            self.assertEqual(self.wire.pending_requests(), [original])
            self.assertIn("I Discarded the Failed Layout Scene", direct.preview(self.host))
            with patch.object(direct, "_wait", side_effect=self.blank_proof(fresh, original)):
                self.assertIn("Failed send released", direct.run(self.host, "directAbandon", "0"))
        self.assertEqual(self.wire.pending_requests(), [])
        self.assertIsNotNone(self.wire.abandoned(original))
        self.assertEqual(self.wire.completed_requests(), [])
        self.assertEqual(self.host.history(), history)
        self.assertNotIn(link.TAG, self.host.tags[self.item])
        for name, data in evidence.items():
            self.assertEqual((folder / name).read_bytes(), data)
        with patch.object(direct, "_wait", side_effect=self.receive):
            self.assertIn("Sent Test Prop", self.send())
        self.assertNotEqual(self.record().token, original["ticket"])
        self.assertEqual(self.wire.pending_requests(), [])

    def test_nonempty_blank_proof_keeps_original_pending(self):
        original, fresh = self.failed_addition()
        with patch.object(self.wire, "_process_dead", return_value=True):
            direct.preview(self.host)
            with patch.object(direct, "_wait", side_effect=self.blank_proof(fresh, original, empty=False)):
                with self.assertRaisesRegex(LinkError, "contains objects"):
                    direct.run(self.host, "directAbandon", "0")
            self.assertIsNone(self.wire.pending_abandon(fresh))
            self.assertIsNone(self.wire.abandoned(original))
            self.assertEqual(self.wire.pending_requests(), [original])
            with patch.object(direct, "_wait", side_effect=self.blank_proof(fresh, original)):
                self.assertIn("Failed send released", direct.run(self.host, "directAbandon", "0"))
        self.assertEqual(self.wire.pending_requests(), [])
        self.assertNotIn(link.TAG, self.host.tags[self.item])

    def test_timed_out_abandonment_proof_cannot_release_later_attempt(self):
        original, fresh = self.failed_addition()
        with patch.object(self.wire, "_process_dead", return_value=True):
            direct.preview(self.host)
            prior = self.wire.new_abandon(fresh, original, acknowledged=True)
            self.assertEqual(self.wire.receive_abandon(fresh), (prior, original))

            def late_receipt(check):
                self.assertNotEqual(check["ticket"], prior["ticket"])
                self.assertEqual(self.wire.pending_abandon(fresh), check)
                with self.assertRaisesRegex(ValueError, "no longer pending"):
                    self.wire.authorize(prior, fresh)
                # Even a delayed signed empty reply for the superseded check
                # cannot qualify the active proof.
                stale = self.wire.reply(prior, "empty", empty=True)
                self.assertEqual(self.wire.receipt(prior), stale)
                return stale

            with self.wire.claim(prior):
                with patch.object(direct, "_wait", side_effect=late_receipt):
                    with self.assertRaisesRegex(LinkError, "verified"):
                        direct.run(self.host, "directAbandon", "0")
            self.assertEqual(self.wire.pending_requests(), [original])
            self.assertIsNone(self.wire.abandoned(original))
            self.assertIsNone(self.wire.pending_abandon(fresh))
            with patch.object(direct, "_wait", side_effect=self.blank_proof(fresh, original)):
                self.assertIn("Failed send released", direct.run(self.host, "directAbandon", "0"))

    def test_abandon_window_change_requires_new_review(self):
        original, fresh = self.failed_addition()
        with patch.object(self.wire, "_process_dead", return_value=True):
            direct.preview(self.host)
            renewed = self.offer(session=fresh["session"], generation=self.wire.wire.new_id(),
                                 abandon_empty=True)
            with patch.object(direct, "_wait") as wait:
                self.assertIn("windows changed", direct.run(self.host, "directAbandon", "0"))
                wait.assert_not_called()
            self.assertEqual(self.wire.pending_requests(), [original])
            self.assertIsNone(self.wire.pending_abandon(renewed))
            with patch.object(direct, "_wait", side_effect=self.blank_proof(renewed, original)):
                self.assertIn("Failed send released", direct.run(self.host, "directAbandon", "0"))

    def test_failed_send_with_matching_native_link_cannot_be_abandoned(self):
        original, fresh = self.failed_addition()
        self.host.tags[self.item][link.TAG] = '{"token": "' + original["ticket"] + '"}'
        with patch.object(self.wire, "_process_dead", return_value=True):
            direct.preview(self.host)
            with patch.object(direct, "_wait") as wait:
                with self.assertRaisesRegex(LinkError, "native link"):
                    direct.run(self.host, "directAbandon", "0")
                wait.assert_not_called()
        self.assertEqual(self.wire.pending_requests(), [original])
        self.assertIsNone(self.wire.abandoned(original))

    def test_cancel_unclaimed_and_corrupt_receipt_do_not_link(self):
        self.offer()
        self.patch(direct, "_wait", return_value=None)
        with self.assertRaisesRegex(LinkError, "unconfirmed"):
            self.send()
        self.assertIn("Cancelled", direct.run(self.host, "directCancel"))
        self.assertEqual(self.wire.pending_requests(), [])
        with patch.object(direct, "_wait", side_effect=lambda request: {"status": "added"}):
            with self.assertRaises(LinkError):
                self.send()
        self.assertNotIn(link.TAG, self.host.tags[self.item])

    def test_refused_addition_after_closed_window_or_changed_selection_clears_journal(self):
        for action in ("directConfirm", "directCancel"):
            with self.subTest(action=action):
                self.host.selected = [self.item]
                offer = self.offer()

                def refused(request):
                    found, data = self.wire.receive(offer)
                    self.assertEqual(found, request)
                    with self.wire.claim(request):
                        self.wire.reply(request, "refused", reason="Failed backup before mutation")
                    return None  # Client missed the immediate notification.

                with patch.object(direct, "_wait", side_effect=refused):
                    with self.assertRaisesRegex(LinkError, "unconfirmed"):
                        self.send()
                self.wire.withdraw(self.session)
                self.host.selected = []
                if action == "directConfirm":
                    with self.assertRaisesRegex(LinkError, "Failed backup"):
                        direct.run(self.host, action)
                else:
                    self.assertIn("No send pending", direct.run(self.host, action))
                self.assertEqual(self.wire.pending_requests(), [])
                self.assertNotIn(link.TAG, self.host.tags[self.item])

    def test_native_edits_during_send_block_link_commit(self):
        self.offer()

        def changed(request):
            result = self.receive(request)
            self.host.meshes[self.item]["points"][0] = (-1, 0, 0)
            return result

        self.patch(direct, "_wait", side_effect=changed)
        with self.assertRaisesRegex(LinkError, "Restore the submitted prop"):
            self.send()
        self.assertNotIn(link.TAG, self.host.tags[self.item])
        self.assertEqual(len(self.wire.pending_requests()), 1)

    def test_reconnect_after_restart_uses_verified_revision_and_window_choice(self):
        self.offer()
        self.patch(direct, "_wait", side_effect=self.receive)
        self.send()
        record = self.record()
        self.assertTrue(direct.is_direct(record))
        self.wire.withdraw(self.session)
        resumed = self.offer("Reopened scene", session=self.wire.wire.new_id())
        other = self.offer("Other scene", session=self.wire.wire.new_id())
        with self.assertRaisesRegex(LinkError, "Several Layout"):
            direct.adopt_revision(self.host, record, "0")
        index = self.host.choices.index(direct._label(resumed))

        def adopted(request):
            found = self.wire.receive_adopt(resumed)
            self.assertEqual(found, request)
            self.assertEqual(self.wire.revision_paths(found["original"], found["revision"]),
                             (record.object, record.shot))
            with self.wire.claim(request):
                return self.wire.reply(request, "adopted", target="10000001",
                                       model_sha=request["model_sha"], shot_sha=request["shot_sha"])

        with patch.object(direct, "_wait", side_effect=adopted):
            self.assertEqual(direct.adopt_revision(self.host, record, str(index)), "Connected")
        self.assertEqual(self.record().to_json(), record.to_json())
        open_layout.adopt_direct.assert_called_with(self.host, record, resumed["session"])
        self.assertNotEqual(resumed["session"], other["session"])

    def test_unconfirmed_private_update_rearms_after_layout_restart_only_on_review(self):
        original_offer = self.offer()
        self.patch(direct, "_wait", side_effect=self.receive)
        self.send()
        previous = self.record()
        wire = open_layout.wire
        key = wire.new_id()

        def invite(record, offer, invitation):
            card = wire.private_invite(invitation, record.shot, record.object, "10000001",
                                       offer["scene"], offer["session"], offer["generation"])
            wire.message(wire.path(invitation, "listen"), card)

        invite(previous, original_offer, key)
        open_layout.run(self.host, "openPair")
        self.host.meshes[self.item]["points"][0] = (-1., 0., 0.)

        def completed_update(ticket):
            request = wire.load(wire.path(key, "request"))
            self.assertEqual(request["ticket"], ticket)
            data = wire.read(wire.path(ticket, "model"))
            model = wire.sibling(previous.object, ticket, "lwo")
            scene_path = wire.sibling(previous.shot, ticket, "lws")
            scene = shot.stage(Path(previous.shot).read_bytes(), previous.object, model,
                               str(Path(previous.shot).parent))
            wire.publish(model, data)
            wire.publish(scene_path, scene)
            wire.message(wire.path(ticket, "reply"), dict(version=1, ticket=ticket, key=key,
                         status="updated", model_sha=wire.digest(data), shot_sha=wire.digest(scene)))
            Path(wire.path(key, "listen")).unlink()
            Path(wire.path(key, "request")).unlink()

        with patch.object(open_layout, "_wait", side_effect=completed_update):
            with self.assertRaisesRegex(LinkError, "No active match"):
                open_layout.run(self.host, "openSend")
        pending = wire.path(previous.token, "pending")
        ticket = wire.load(pending)["ticket"]
        old_native = self.record().to_json(), self.host.history(), Path(pending).read_bytes()
        self.wire.withdraw(self.session)
        new_offer = self.offer("Reopened", session=wire.new_id(), generation=wire.new_id())
        other = self.offer("Elsewhere", session=wire.new_id(), generation=wire.new_id())
        with self.assertRaises(LinkError):
            open_layout.run(self.host, "openConfirm")
        self.assertFalse(open_layout._reviewed)
        with self.assertRaisesRegex(LinkError, "Several Layout windows.*Check Connection"):
            open_layout.run(self.host, "openPair", "0")
        index = self.host.choices.index(direct._label(new_offer))

        def adopted(request):
            found = self.wire.receive_adopt(new_offer)
            self.assertEqual(found, request)
            model, scene = self.wire.revision_paths(found["original"], found["revision"])
            self.assertEqual(found["revision"], ticket)
            updated = link.Link(object=model, shot=scene)
            invite(updated, new_offer, wire.new_id())
            with self.wire.claim(request):
                return self.wire.reply(request, "adopted", target="10000001",
                                       model_sha=request["model_sha"], shot_sha=request["shot_sha"])

        def attest(answer):
            probe, = self.root.glob("*.probe")
            request = wire.load(str(probe))
            wire.message(answer, dict(version=1, ticket=request["ticket"],
                                      key=request["invite"]["key"], status="current",
                                      live_scene="verified-live-scene"))

        with patch.object(direct, "_wait", side_effect=adopted) as readback, \
                patch.object(open_layout, "_wait_for_file", side_effect=attest) as proof:
            self.assertIn("Check Layout window", open_layout.run(self.host, "openPair", str(index)))
            self.assertEqual(old_native, (self.record().to_json(), self.host.history(), Path(pending).read_bytes()))
            self.assertEqual(open_layout._reviewed[ticket][0]["session"], new_offer["session"])
            self.assertFalse(self.wire.pending_adopt(new_offer))
            self.assertEqual(readback.call_count, 1)
            self.assertEqual(proof.call_count, 1)
            self.assertIn("Updated the open Layout prop", open_layout.run(self.host, "openConfirm", "0"))
            self.assertEqual(proof.call_count, 2)
        self.assertFalse(Path(pending).exists())
        self.assertEqual(self.record().revision, previous.revision + 1)
        self.assertEqual(self.record().targets, previous.targets)
        self.assertTrue(self.record().object.endswith("-op-" + ticket + ".lwo"))
        self.assertFalse(self.wire.pending_adopt(other))

    def test_reconnect_refuses_mismatched_private_pair(self):
        self.offer()
        self.patch(direct, "_wait", side_effect=self.receive)
        self.send()
        record = self.record()
        record.shot = str(Path(record.shot).with_name("Unrelated.lws"))
        self.host.set_tag(self.item, link.TAG, record.to_json())
        self.assertTrue(direct.is_direct(record))
        with self.assertRaisesRegex(LinkError, "authorized revision pair"):
            direct.adopt_revision(self.host, record)

    def test_translated_first_send_retains_original_pivot_for_every_model_update(self):
        self.host.translation = [.25, -.1, 2.]
        self.offer()
        self.patch(direct, "_wait", side_effect=self.receive)
        self.assertIn("Sent Test Prop", self.send())
        record = self.record()
        pivot = struct.pack(">3f", .25, -.1, -2.)
        self.assertEqual(record.pivots, [pivot.hex()])
        self.assertEqual(layers.pivots(Path(record.object).read_bytes()), [pivot])
        with self.assertRaises(open_model.Unchanged):
            open_model.prepare(self.host, [self.item])
        # Layout now owns item placement. Moving the source item doesn't
        # silently move the live animated prop or change its geometry.
        self.host.translation = [4., 5., 6.]
        with self.assertRaises(open_model.Unchanged):
            open_model.prepare(self.host, [self.item])
        self.host.meshes[self.item]["points"][0] = (-.5, 0., 0.)
        plan = open_model.prepare(self.host, [self.item])
        self.assertEqual(plan.changed, ("geometry",))
        self.assertEqual(layers.pivots(plan.data), [pivot])

    def transformed_export(self, host, entry, placement):
        provisional = link.Link(ids=[entry["id"]], pivots=[bytes(12).hex()])
        data, notes = link.export(host, provisional)
        x, y, z = host.translation
        rx, ry, rz = host.rotation
        # The real channel extraction and coordinate proof are covered by
        # the native recipe; the fake supplies deterministic signed channels.
        return data, notes, (x, y, -z, -ry, -rx, rz, *host.scale)

    def test_transformed_send_requires_matching_companion_and_keeps_local_geometry(self):
        self.host.rotation = [.2, .1, 0.]
        self.host.scale = [1.2, .8, 1.5]
        self.host.translation = [.5, 1., -.25]
        export = self.patch(direct.direct_placement, "scene_export", side_effect=self.transformed_export)
        self.offer(scene_import=False)
        with self.assertRaisesRegex(LinkError, "matching Layout companion"):
            self.send()
        self.assertFalse(self.wire.pending_requests())
        self.offer(scene_import=True)
        self.patch(direct, "_wait", side_effect=self.receive)
        self.assertIn("Sent Test Prop", self.send())
        record = self.record()
        self.assertEqual(record.pivots, [bytes(12).hex()])
        original, = self.wire.completed_requests()
        self.assertEqual(original["placement"], [.5, 1., .25, -.1, -.2, 0., 1.2, .8, 1.5])
        self.assertEqual(original["client"]["placement"], original["placement"])
        self.assertTrue(Path(self.wire.source_scene_path(original)).is_file())
        self.assertGreater(export.call_count, 0)
        with self.assertRaises(open_model.Unchanged):
            open_model.prepare(self.host, [self.item])
        self.host.meshes[self.item]["points"][0] = (-.5, 0., 0.)
        changed = open_model.prepare(self.host, [self.item])
        self.assertEqual(changed.changed, ("geometry",))
        self.assertEqual(layers.pivots(changed.data), [bytes(12)])

    def test_changed_pending_source_placement_refuses_even_with_same_local_mesh(self):
        self.host.rotation = [.2, 0., 0.]
        self.patch(direct.direct_placement, "scene_export", side_effect=self.transformed_export)
        self.offer()
        self.patch(direct, "_wait", side_effect=lambda request: self.receive(request, lost=True))
        with self.assertRaisesRegex(LinkError, "unconfirmed"):
            self.send()
        self.host.rotation = [.4, 0., 0.]
        with self.assertRaisesRegex(LinkError, "Restore the submitted prop placement"):
            direct.run(self.host, "directConfirm")
        self.assertNotIn(link.TAG, self.host.tags[self.item])
        self.assertEqual(len(self.wire.pending_requests()), 1)

    def test_transformed_verified_scene_with_wrong_channels_cannot_commit_link(self):
        self.host.rotation = [.2, 0., 0.]
        self.patch(direct.direct_placement, "scene_export", side_effect=self.transformed_export)
        self.offer()

        def wrong(request):
            found, _ = self.wire.receive(self.wire.offers()[0])
            self.assertEqual(found, request)
            fields = self.verified(request)
            target = Path(self.wire.ticket_dir(request["ticket"])) / "verified.lws"
            scene = target.read_bytes()
            # Change the actual imported translation, despite a validly
            # authenticated receipt for the changed verified scene.
            scene = scene.replace(b"Key 0 0 0 0 0 0 0 0 0", b"Key 9 0 0 0 0 0 0 0 0", 1)
            target.write_bytes(scene)
            fields["shot_sha"] = self.wire.wire.digest(scene)
            with self.wire.claim(request):
                return self.wire.reply(request, "added", **fields)

        self.patch(direct, "_wait", side_effect=wrong)
        with self.assertRaisesRegex(LinkError, "unexpected transform"):
            self.send()
        self.assertNotIn(link.TAG, self.host.tags[self.item])
        self.assertEqual(len(self.wire.pending_requests()), 1)

    def test_nonpositive_scale_and_evaluated_rotation_mismatch_refuse_before_launch(self):
        launch = Mock()
        self.host.scale = [-1., 1., 1.]
        with self.assertRaisesRegex(LinkError, "mirrored"):
            self.send(launch=launch)
        self.host.scale = [1., 1., 1.]
        self.host.rotation = [.2, 0., 0.]
        self.host.evaluated_world = [[1.,0.,0.,0.], [0.,1.,0.,0.],
                                     [0.,0.,1.,0.], [0.,0.,0.,1.]]
        with self.assertRaisesRegex(LinkError, "evaluated placement"):
            self.send(launch=launch)
        launch.assert_not_called()
        self.assertFalse(self.wire.pending_requests())

    def test_shear_and_unreported_evaluated_placement_refuse_before_request(self):
        self.offer()
        launch = Mock()
        self.host.shear = [.25, 0., 0.]
        with self.assertRaisesRegex(LinkError, "sheared"):
            self.send(launch=launch)
        self.host.shear = [0., 0., 0.]
        self.host.evaluated_world = [[1.,0.,0.,0.], [.25,1.,0.,0.],
                                     [0.,0.,1.,0.], [0.,0.,0.,1.]]
        with self.assertRaisesRegex(LinkError, "evaluated placement"):
            self.send(launch=launch)
        self.assertFalse(self.wire.pending_requests())
        self.assertNotIn(link.TAG, self.host.tags[self.item])
        launch.assert_not_called()

    def test_translation_that_loses_model_precision_is_refused(self):
        self.offer()
        self.host.translation = [1e9, 0., 0.]
        launch = Mock()
        with self.assertRaisesRegex(LinkError, "precision"):
            self.send(launch=launch)
        launch.assert_not_called()
        self.assertFalse(self.wire.pending_requests())

    def test_invalid_selection_and_unsupported_mesh_avoid_remote_mutation(self):
        self.offer()
        self.host.selected = []
        with self.assertRaisesRegex(LinkError, "exactly one"):
            self.send()
        self.host.selected = [self.item]
        self.host.meshes[self.item]["weights"] = {"Rig": {0: 1.0}}
        with self.assertRaisesRegex(LinkError, "Weight"):
            self.send()
        self.assertFalse(self.wire.pending_requests())


@unittest.skipUnless(HOST, "Set OPERANDI_MCP to exercise the real host")
class NativeDirectClientTests(unittest.TestCase):
    def test_unsaved_mesh_prepare_and_headless_readiness_refusal_preserve_document(self):
        run_recipe(self, '''
from lwo_link import direct_send as direct, open_guard
from unittest.mock import patch
item=op.put_items([{"name":"Direct Prop", "points":[[0,0,0],[1,0,0],[0,1,0]],"polygons":[[0,1,2]]}])[0]
before=op.history(), op.items()
try:
    native_ready=op.query("operandi.tool.ready")
except op.CommandError:
    try:
        open_guard.require_idle(op)
    except link.LinkError as e:
        assert "compatible host" in str(e),e
    else:
        raise AssertionError("The older host was accepted without readiness proof")
else:
    assert native_ready is True, native_ready
    open_guard.require_idle(op)
assert (op.history(),op.items())==before
# Only the generic readiness query is simulated on the older native host.
original_query=op.query
def gui_ready(command,*args,**kwargs):
    if command=="operandi.tool.ready":
        assert not args and not kwargs
        return True
    return original_query(command,*args,**kwargs)
with patch.object(op,"query",side_effect=gui_ready):
    plan=direct._prepare(op)
assert plan.item==item and plan.name=="Direct Prop" and plan.data[:4]==b"FORM"
assert (op.history(),op.items())==before
''')

    def test_translated_authenticated_addition_native_undo_redo_and_reopen(self):
        run_recipe(self, '''
import sys, struct
from lwo_link import direct_send as direct, layers, open_layout, object_link as link
from unittest.mock import patch
item=op.put_items([{"name":"Direct Prop", "points":[[0,0,0],[1,0,0],[0,.2,0]],"polygons":[[0,1,2]],"position":[.1,-.2,3.]}])[0]
world=root/"World expected.lwo"
op.export_file(world,format="lwo3",items=[item],local=False)
pivot=layers.pivots(world.read_bytes())[0]
assert pivot==struct.pack(">3f",.1,-.2,-3.),pivot
transport=direct.direct_wire
inbox=root / "private-inbox"
inbox.mkdir(mode=0o700)
transport.wire.inbox=lambda: str(inbox)
transport.initialize()
transport.mark_enabled()
offer=transport.advertise(transport.wire.new_id(),transport.wire.new_id(),"Untitled")
def verified(request):
    received,data=transport.receive(offer)
    assert received==request
    folder=Path(transport.ticket_dir(request["ticket"]))
    scene=b"LWSC\\n8\\nLoadObjectLayer 1 10000001 model.lwo\\nObjectMotion\\n"
    (folder / "verified.lws").write_bytes(scene)
    with transport.claim(request):
        return transport.reply(request,"added",target="10000001", model_sha=request["sha"], shot_sha=transport.wire.digest(scene))
previous=op.history()
original_query=op.query
def gui_ready(command,*args,**kwargs):
    if command=="operandi.tool.ready":
        assert not args and not kwargs
        return True
    return original_query(command,*args,**kwargs)
with patch.object(op,"query",side_effect=gui_ready), patch.object(direct.sys,"platform","darwin"), patch.object(direct.layout_setup,"layout_processes",return_value=set()), patch.object(direct,"_wait",side_effect=verified), patch.object(open_layout,"adopt_direct"):
    assert "Sent Direct Prop" in direct.run(op,"directSend")
    record=link.selected_link(op)
    literal=record.to_json()
    assert record.targets==["10000001:1"] and len(op.history()["undo"])==len(previous["undo"])+1
    assert record.pivots==[pivot.hex()] and layers.pivots(Path(record.object).read_bytes())==[pivot]
    op.undo()
    assert not op.tag(item,link.TAG)
    try:
        direct.run(op,"directSend")
    except link.LinkError as e:
        assert "already been sent" in str(e),e
    else:
        raise AssertionError("A native Undo allowed a duplicate prop")
    op.redo()
    assert op.tag(item,link.TAG)==literal
(root/"link.json").write_text(literal)
''', 'scene_save', 'scene_load', '''
from lwo_link import open_model, object_link as link, layers
record=link.selected_link(op)
assert record.to_json()==(root/"link.json").read_text()
item=record.ids[0]
try:
    open_model.prepare(op,[item])
except open_model.Unchanged:
    pass
else:
    raise AssertionError("A translated prop changed on its first unchanged update")
mesh=op.mesh_get(item)
points=mesh["points"]
points[0]=[-0.5,0,0]
op.mesh_set(points,item=item)
plan=open_model.prepare(op,[item])
assert plan.record.targets==["10000001:1"] and plan.changed==("geometry",)
assert layers.pivots(plan.data)==[bytes.fromhex(record.pivots[0])]
''')

    def test_native_shear_refuses_without_touching_history_or_request(self):
        run_recipe(self, '''
from lwo_link import direct_send as direct
from unittest.mock import patch, Mock
item=op.put_items([{"name":"Sheared Prop", "points":[[0,0,0],[1,0,0],[0,1,0]],"polygons":[[0,1,2]]}])[0]
op.run("item.channel",item=item,name="shearXY",value=.25)
assert op.scene_snapshot(transforms=True)["meshes"][-1]["world"][1][0]==.25
before=op.history(),op.items(),op.mesh_get(item,data=True)
transport=direct.direct_wire
inbox=root/"private-inbox"
inbox.mkdir(mode=0o700)
transport.wire.inbox=lambda: str(inbox)
original_query=op.query
def gui_ready(command,*args,**kwargs):
    if command=="operandi.tool.ready":
        return True
    return original_query(command,*args,**kwargs)
launch=Mock()
with patch.object(op,"query",side_effect=gui_ready),patch.object(direct.sys,"platform","darwin"):
    try:
        direct.run(op,"directSend",launch=launch)
    except link.LinkError as error:
        assert "sheared" in str(error) or "evaluated placement" in str(error),error
    else:
        raise AssertionError("A sheared prop was accepted")
assert (op.history(),op.items(),op.mesh_get(item,data=True))==before
assert not transport.pending_requests()
launch.assert_not_called()
''')

    def test_native_static_scene_export_preserves_local_mesh_and_all_rotation_orders(self):
        run_recipe(self, '''
from lwo_link import direct_send as direct, layers, lwo3
from unittest.mock import patch
item=op.put_items([{"name":"Asymmetric", "points":[[0,0,0],[1,0,0],[0,.2,0]],"polygons":[[0,1,2]],
                    "position":[.5,1.,-.25],"rotation":[.3,.2,.1],"scale":[1.2,.8,2.]}])[0]
original_query=op.query
def gui_ready(command,*args,**kwargs):
    if command=="operandi.tool.ready":
        return True
    return original_query(command,*args,**kwargs)
with patch.object(op,"query",side_effect=gui_ready):
    for order in ("XYZ","ZXY","XZY","YXZ","YZX","ZYX"):
        op.run("item.channel",item=item,name="rotOrder",value=order)
        before=op.history(),op.items(),op.mesh_get(item,data=True)
        plan=direct._prepare(op)
        repeated=direct._prepare(op)
        assert plan==repeated
        assert len(plan.placement)==9 and plan.placement[:3]==(.5,1.,.25),plan.placement
        assert all(abs(a-b)<1e-12 for a,b in zip(plan.placement[6:],(1.2,.8,2.))),plan.placement
        assert not any(__import__("struct").unpack(">3f",layers.pivots(plan.data)[0]))
        local=root/(order+" local.lwo")
        op.export_file(local,format="lwo3",items=[item],local=True)
        assert plan.data==local.read_bytes()
        assert (op.history(),op.items(),op.mesh_get(item,data=True))==before
''')

    def test_transformed_authenticated_native_link_reopen_updates_local_points(self):
        run_recipe(self, '''
from lwo_link import direct_send as direct, layers, open_layout, object_link as link
from unittest.mock import patch
item=op.put_items([{"name":"Asymmetric", "points":[[0,0,0],[1,0,0],[0,.2,0]],"polygons":[[0,1,2]],
                    "position":[.5,1.,-.25],"rotation":[.3,.2,.1],"scale":[1.2,.8,2.]}])[0]
transport=direct.direct_wire
inbox=root/"private-inbox"
inbox.mkdir(mode=0o700)
transport.wire.inbox=lambda: str(inbox)
transport.initialize()
transport.mark_enabled()
offer=transport.advertise(transport.wire.new_id(),transport.wire.new_id(),"Untitled",scene_import=True)
def verified(request):
    found,data=transport.receive(offer)
    assert found==request and all(abs(a-b)<1e-12 for a,b in zip(request["placement"][6:],[1.2,.8,2.]))
    scene=transport.source_scene(request)
    assert transport.wire.digest(scene)==request["scene_sha"]
    folder=Path(transport.ticket_dir(request["ticket"]))
    actual=scene.replace(b"LoadObjectLayer 1 10000000 ",b"LoadObjectLayer 1 10000001 ",1)
    actual=actual.replace(b"PivotPosition 0 0 0\\n",b"PivotPosition 0 0 0\\nPivotRotation 0 0 0\\n",1)
    (folder/"verified.lws").write_bytes(actual)
    with transport.claim(request):
        return transport.reply(request,"added",target="10000001",model_sha=request["sha"],shot_sha=transport.wire.digest(actual))
original_query=op.query
def gui_ready(command,*args,**kwargs):
    if command=="operandi.tool.ready":
        return True
    return original_query(command,*args,**kwargs)
before=op.history()
with patch.object(op,"query",side_effect=gui_ready), patch.object(direct.sys,"platform","darwin"), patch.object(direct.layout_setup,"layout_processes",return_value=set()), patch.object(direct,"_wait",side_effect=verified), patch.object(open_layout,"adopt_direct"):
    assert "Sent Asymmetric" in direct.run(op,"directSend")
    record=link.selected_link(op)
    literal=record.to_json()
    assert len(op.history()["undo"])==len(before["undo"])+1
    assert record.targets==["10000001:1"]
    assert not any(__import__("struct").unpack(">3f",bytes.fromhex(record.pivots[0])))
    op.undo()
    assert not op.tag(item,link.TAG)
    op.redo()
    assert op.tag(item,link.TAG)==literal
(root/"link.json").write_text(literal)
''', 'scene_save', 'scene_load', '''
from lwo_link import open_model, object_link as link, lwo3
record=link.selected_link(op)
assert record.to_json()==(root/"link.json").read_text()
item=record.ids[0]
try:
    open_model.prepare(op,[item])
except open_model.Unchanged:
    pass
else:
    raise AssertionError("A transformed prop's local model changed on an unchanged update")
points=op.mesh_get(item)["points"]
points[0]=[-.5,0.,0.]
op.mesh_set(points,item=item)
changed=open_model.prepare(op,[item])
assert changed.changed==("geometry",)
local=root/"Expected local update.lwo"
op.export_file(local,format="lwo3",items=[item],local=True)
assert lwo3.inspect(changed.data)["geometry"]==lwo3.inspect(local.read_bytes())["geometry"]
''')
