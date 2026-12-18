"""Failures before a Layout addition always receive a signed refusal."""
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_live_mesh import _prop
from test_direct_wire import PLACEMENT
import operandi_direct_listener as listener
import operandi_direct_wire as direct_wire
import operandi_wire as wire


class ListenerTests(unittest.TestCase):
    def test_unverified_model_construction_cannot_leave_a_claim_stuck(self):
        with tempfile.TemporaryDirectory() as folder:
            inbox = Path(folder).resolve()
            with patch.object(wire, "inbox", return_value=str(inbox)):
                direct_wire.initialize()
                direct_wire.mark_enabled()
                offer = direct_wire.advertise(wire.new_id(), wire.new_id(), "Untitled")
                request = direct_wire.new_request(offer, _prop())
                received, staged = direct_wire.receive(offer)
                self.assertEqual(received, request)
                added = Mock()
                companion = listener.DirectListener(Mock(), added)
                with patch.object(listener.addition, "Addition", side_effect=ValueError("Invalid live object path")):
                    companion._add(request, staged)
                answer = direct_wire.receipt(request)
                self.assertEqual(answer["status"], "refused")
                self.assertIn("Invalid live object path", answer["reason"])
                added.assert_not_called()
                direct_wire.finish(request)
                self.assertEqual(direct_wire.pending_requests(), [])


class _Layout:
    LWEVNT_NOTIFY_SCENE_CLEAR_STARTING = 275
    LWEVNT_NOTIFY_SCENE_CLEAR_COMPLETE = 276
    LWEVNT_NOTIFY_SCENE_LOAD_STARTING = 277
    LWEVNT_NOTIFY_SCENE_LOAD_COMPLETE = 278
    LWEVNT_NOTIFY_SCENE_SAVE_STARTING = 279
    LWEVNT_NOTIFY_SCENE_SAVE_COMPLETE = 280
    LWEVNT_NOTIFY_ITEM_ADDED = 281
    LWEVNT_NOTIFY_ITEM_REMOVING = 282
    LWEVNT_NOTIFY_ITEM_REPARENTED = 283
    LWEVNT_NOTIFY_RENDER_STARTING = 273
    LWEVNT_NOTIFY_RENDER_COMPLETE = 274
    LWEVNT_NOTIFY_RENDER_FRAME_STARTING = 265
    LWEVNT_NOTIFY_RENDER_FRAME_COMPLETE = 272

    def __init__(self):
        self.scene = SimpleNamespace(filename="", loadInProgress=False)
        self.interface = SimpleNamespace(curTime=17 / 24.)
        self.command = Mock(return_value=1)

    def LWSceneInfo(self):
        return self.scene

    def LWInterfaceInfo(self):
        return self.interface


class ImportBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        inbox = patch.object(wire, "inbox", return_value=str(Path(temp.name).resolve()))
        inbox.start()
        self.addCleanup(inbox.stop)
        direct_wire.initialize()
        direct_wire.mark_enabled()

    def setup_abandon(self):
        old = direct_wire.advertise(wire.new_id(), wire.new_id(), "Previous scene")
        original = direct_wire.new_request(old, _prop())
        direct_wire.receive(old)
        direct_wire.reply(original, "recovery", reason="Failed addition")
        lw = _Layout()
        lw.scene.filename = "(unnamed)"
        companion = listener.DirectListener(lw, Mock())
        companion.closed = False
        companion._refresh()
        self.assertEqual(companion.offer["scene"], "Untitled")
        self.assertEqual(companion.offer["abandon_empty"], 1)
        return lw, companion, original

    def test_abandon_empty_is_read_only(self):
        lw, companion, original = self.setup_abandon()
        with patch.object(direct_wire, "_process_dead", return_value=True):
            request = direct_wire.new_abandon(companion.offer, original, acknowledged=True)
            with patch.object(listener.addition, "objects", return_value={}) as objects:
                self.assertTrue(companion.tick())
            objects.assert_called_once_with(lw)
            self.assertEqual(direct_wire.receipt(request)["status"], "empty")
            self.assertIs(direct_wire.receipt(request)["empty"], True)
        lw.command.assert_not_called()
        companion.on_added.assert_not_called()

    def test_abandon_refuses_populated_scene_or_null(self):
        for found in ({"10000000": "a.lwo"}, {"10000000": None}):
            with self.subTest(found=found):
                lw, companion, original = self.setup_abandon()
                with patch.object(direct_wire, "_process_dead", return_value=True):
                    request = direct_wire.new_abandon(companion.offer, original, acknowledged=True)
                    with patch.object(listener.addition, "objects", return_value=found):
                        companion.tick()
                    answer = direct_wire.receipt(request)
                    self.assertEqual(answer["status"], "recovery")
                    self.assertIn("empty Untitled", answer["reason"])
                lw.command.assert_not_called()
                companion.on_added.assert_not_called()

    def test_abandon_rechecks_live_generation_after_read_only_proof(self):
        lw, companion, original = self.setup_abandon()
        with patch.object(direct_wire, "_process_dead", return_value=True):
            request = direct_wire.new_abandon(companion.offer, original, acknowledged=True)
            def changed(_):
                companion.notice(lw.LWEVNT_NOTIFY_SCENE_CLEAR_STARTING)
                return {}
            with patch.object(listener.addition, "objects", side_effect=changed):
                companion.tick()
            self.assertEqual(direct_wire.receipt(request)["status"], "recovery")
        lw.command.assert_not_called()
        companion.on_added.assert_not_called()

    def setup_addition(self):
        lw = _Layout()
        added = Mock()
        companion = listener.DirectListener(lw, added)
        companion.closed = False
        companion.busy = True
        companion.active = listener.addition.scene_name(lw)
        companion.offer = direct_wire.advertise(companion.session, companion.generation, companion.scene_name())
        staged = _prop()
        request = direct_wire.new_request(companion.offer, staged, placement=PLACEMENT)
        self.assertEqual(direct_wire.receive(companion.offer), (request, staged))
        change = SimpleNamespace(frame=lw.interface.curTime, changed=False)
        self.assertTrue(companion.valid())
        return lw, companion, request, staged, change

    def send_events(self, companion, codes):
        def command(_):
            self.assertFalse(companion.valid(), "An import in progress cannot authorize another request")
            for code in codes:
                companion.notice(code)
            return 1
        return command

    def test_exact_synchronous_import_is_one_use_and_keeps_generation(self):
        lw, companion, request, staged, change = self.setup_addition()
        before = companion.generation
        # A28 contains benign scene/mesh/UI notifications between boundaries.
        lw.command.side_effect = self.send_events(companion, (277, 288, 284, 284, 281, 278, 309, 256))
        with direct_wire.claim(request):
            companion._import_scene(request, staged, change)
            self.assertTrue(change.changed)
            self.assertTrue(companion.valid())
            self.assertEqual(companion.generation, before)
            self.assertIsNone(companion.import_events)
            with self.assertRaisesRegex(ValueError, "not a new guarded addition"):
                companion._import_scene(request, staged, change)
        expected = "LoadElementsFromScene 1 " + direct_wire.source_scene_path(request).replace("\\", "/")
        lw.command.assert_called_once_with(expected)

    def test_extra_missing_reversed_and_unexpected_boundaries_invalidate_generation(self):
        sequences = ((277, 278), (278, 277, 281), (277, 277, 281, 278),
                     (277, 281, 278, 278), (277, 281, 281, 278), (277, 281, 282, 278),
                     (277, 275, 281, 278), (277, 281, 273, 278), (277, 279, 281, 278),
                     (277, 281, 283, 278))
        for events in sequences:
            with self.subTest(events=events):
                lw, companion, request, staged, change = self.setup_addition()
                lw.command.side_effect = self.send_events(companion, events)
                with direct_wire.claim(request), self.assertRaisesRegex(ValueError, "synchronous"):
                    companion._import_scene(request, staged, change)
                self.assertTrue(change.changed)
                self.assertTrue(companion.invalidated)
                self.assertIsNone(companion.import_events)
                self.assertFalse(companion.valid())
                before = companion.generation
                companion._refresh()
                self.assertNotEqual(companion.generation, before)

    def test_scene_frame_thread_or_generation_change_fail_even_with_expected_events(self):
        for mutation in ("filename", "frame", "generation", "loading", "thread"):
            with self.subTest(mutation=mutation):
                lw, companion, request, staged, change = self.setup_addition()
                def command(_):
                    companion.notice(277)
                    if mutation == "thread":
                        with patch.object(listener, "get_ident", return_value=companion.thread + 1):
                            companion.notice(281)
                    else:
                        companion.notice(281)
                    companion.notice(278)
                    if mutation == "filename":
                        lw.scene.filename = "Different.lws"
                    elif mutation == "frame":
                        lw.interface.curTime += 1
                    elif mutation == "generation":
                        companion.generation = wire.new_id()
                    elif mutation == "loading":
                        lw.scene.loadInProgress = True
                    return 1
                lw.command.side_effect = command
                with direct_wire.claim(request), self.assertRaisesRegex(ValueError, "synchronous"):
                    companion._import_scene(request, staged, change)
                self.assertTrue(companion.invalidated)
                self.assertIsNone(companion.import_events)

    def test_external_or_late_scene_load_never_uses_the_import_exemption(self):
        lw, companion, request, staged, change = self.setup_addition()
        companion.notice(277)
        self.assertFalse(companion.valid())
        with direct_wire.claim(request), self.assertRaisesRegex(ValueError, "scene changed"):
            companion._import_scene(request, staged, change)
        self.assertFalse(change.changed)
        lw.command.assert_not_called()
        before = companion.generation
        companion._refresh()
        self.assertNotEqual(companion.generation, before)
        companion.notice(278)
        self.assertTrue(companion.invalidated, "A completion after returning is an ordinary scene boundary")

    def test_cancelled_or_tampered_source_before_import_cannot_call_layout(self):
        for failure in ("cancel", "scene", "model"):
            with self.subTest(failure=failure):
                lw, companion, request, staged, change = self.setup_addition()
                if failure == "cancel":
                    self.assertFalse(direct_wire.cancel(request))
                elif failure == "scene":
                    Path(direct_wire.source_scene_path(request)).write_bytes(b"changed after claim")
                else:
                    (Path(direct_wire.ticket_dir(request["ticket"])) / "model.lwo").write_bytes(b"changed after claim")
                with direct_wire.claim(request), self.assertRaises(ValueError):
                    companion._import_scene(request, staged, change)
                self.assertFalse(change.changed)
                lw.command.assert_not_called()

    def test_cancellation_arriving_during_final_model_read_refuses_before_command(self):
        lw, companion, request, staged, change = self.setup_addition()
        read = wire.read
        model = str(Path(direct_wire.ticket_dir(request["ticket"])) / "model.lwo")
        def read_and_cancel(path, *args, **kwargs):
            data = read(path, *args, **kwargs)
            if path == model:
                self.assertFalse(direct_wire.cancel(request))
            return data
        with direct_wire.claim(request), patch.object(wire, "read", side_effect=read_and_cancel):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                companion._import_scene(request, staged, change)
        self.assertFalse(change.changed)
        lw.command.assert_not_called()

    def test_transformed_addition_late_tampering_is_refused_or_verified_failure_is_recovery(self):
        for problem, expected in (("tamper", "refused"), ("readback", "recovery"), (None, "added")):
            with self.subTest(problem=problem):
                lw, companion, request, staged, change = self.setup_addition()
                folder = Path(direct_wire.ticket_dir(request["ticket"]))
                change.after = str(folder / "verified.lws")
                change.model = str(folder / "model.lwo")
                def apply_addition(data, authorize, placement, import_scene):
                    self.assertEqual(data, staged)
                    self.assertEqual(placement, list(PLACEMENT))
                    authorize()
                    if problem == "tamper":
                        (folder / "source.lws").write_bytes(b"changed at the final check")
                    import_scene()
                    if problem == "readback":
                        raise ValueError("Verified addition changed an existing scene row")
                    return "10000001", "a" * 64, wire.digest(staged)
                change.apply = apply_addition
                lw.command.side_effect = self.send_events(companion, companion.import_sequence)
                with patch.object(listener.addition, "Addition", return_value=change):
                    companion._add(request, staged)
                self.assertEqual(direct_wire.receipt(request)["status"], expected)
                if problem == "tamper":
                    lw.command.assert_not_called()
                    self.assertFalse(change.changed)
                else:
                    lw.command.assert_called_once()
                    self.assertTrue(change.changed)
                if problem == "readback":
                    self.assertTrue(companion.invalidated)
                elif problem is None:
                    self.assertTrue(companion.valid())
                    companion.on_added.assert_called_once_with(change.after, change.model, "10000001")
                if problem:
                    companion.on_added.assert_not_called()
