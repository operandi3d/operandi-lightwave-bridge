"""Authenticate, address and journal first sends without loading Layout."""
import json
import os
from pathlib import Path
import tempfile
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kits/lwo_link/layout"))
import operandi_direct_scene as scene_source
import operandi_direct_wire as direct
import operandi_wire as wire


PLACEMENT = (2.125, 1.25, 3.375, -0.438499548695476, -0.077085349371526,
             0.27651307369075245, 0.8, 1.2, 1.5)


class DirectWireTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.inbox = Path(temp.name).resolve()
        work = patch.object(wire, "inbox", return_value=str(self.inbox))
        work.start()
        self.addCleanup(work.stop)
        self.session = wire.new_id()
        self.generation = wire.new_id()
        self.model = b"model bytes"

    def offer(self, scene="Untitled", session=None, generation=None):
        direct.initialize()
        return direct.advertise(session or self.session, generation or self.generation, scene)

    def edit_record(self, name, **changes):
        record = json.loads(name.read_text())
        record.update(changes)
        name.write_text(json.dumps(record))

    def test_transformed_request_authenticates_both_canonical_staged_files(self):
        offer = self.offer()
        self.assertEqual(offer["scene_import"], 1)
        request = direct.new_request(offer, self.model, placement=PLACEMENT)
        self.assertEqual(request["placement"], list(PLACEMENT))
        self.assertEqual(request["scene_import"], 1)
        folder = Path(direct.ticket_dir(request["ticket"]))
        raw = scene_source.scene_bytes(str(folder / "model.lwo"), PLACEMENT)
        self.assertEqual((folder / "source.lws").read_bytes(), raw)
        self.assertEqual(request["scene_sha"], wire.digest(raw))
        self.assertEqual(direct.source_scene(request), raw)
        self.assertEqual(Path(direct.source_scene_path(request)), folder / "source.lws")
        self.assertEqual(direct.receive(offer), (request, self.model))
        with direct.claim(request):
            direct.authorize(request, offer)
            self.assertEqual(direct.source_scene(request), raw)
            self.assertIsNone(direct.receive(offer))

    def test_source_scene_is_only_one_root_object_and_nine_static_keys(self):
        model = str(self.inbox / "New Prop.lwo")
        raw = scene_source.scene_bytes(model, PLACEMENT).decode("ascii")
        lines = raw.splitlines()
        self.assertEqual(lines[:2], ["LWSC", "8"])
        self.assertEqual([line for line in lines if line.startswith("LoadObjectLayer ")],
                         ["LoadObjectLayer 1 10000000 " + model.replace("\\", "/")])
        self.assertEqual([line for line in lines if line.startswith("Channel ")],
                         ["Channel " + str(index) for index in range(9)])
        key_rows = [line.split() for line in lines if line.startswith("  Key ")]
        self.assertEqual([float(row[1]) for row in key_rows], list(PLACEMENT))
        self.assertTrue(all(row[2:] == ["0"] * 8 for row in key_rows))
        self.assertIn("RotationOrder 3", lines)
        self.assertIn("PivotPosition 0 0 0", lines)
        self.assertNotIn("AddCamera", raw)
        self.assertNotIn("Plugin", raw)
        for path in ("relative.lwo", model + "\nAddCamera 30000000", model[:-4] + ".lws",
                     str(self.inbox) + "/../outside.lwo", "//untrusted/prop.lwo"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "simple local"):
                scene_source.scene_bytes(path, PLACEMENT)

    def test_invalid_placements_decline_before_staging(self):
        offer = self.offer()
        for placement in (PLACEMENT[:8], PLACEMENT + (1,), "123456789", (True,) + PLACEMENT[1:],
                          (float("nan"),) + PLACEMENT[1:], (float("inf"),) + PLACEMENT[1:],
                          (10 ** 1000,) + PLACEMENT[1:], ("1",) + PLACEMENT[1:],
                          PLACEMENT[:6] + (0, 1, 1), PLACEMENT[:6] + (1, -1, 1)):
            with self.subTest(placement=str(placement)[:70]), self.assertRaises(ValueError):
                direct.new_request(offer, self.model, placement=placement)
        self.assertEqual(direct.pending_requests(), [])
        self.assertFalse(any(Path(direct.root(), name).is_dir() for name in os.listdir(direct.root())))

    def test_legacy_offer_and_capability_downgrade_refuse_transformed_requests(self):
        direct.initialize()
        legacy = direct.advertise(self.session, self.generation, "Untitled", scene_import=False)
        self.assertNotIn("scene_import", legacy)
        with self.assertRaisesRegex(ValueError, "cannot import transformed"):
            direct.new_request(legacy, self.model, placement=PLACEMENT)
        self.assertEqual(direct.pending_requests(), [])
        plain = direct.new_request(legacy, self.model)
        self.assertNotIn("placement", plain)
        self.assertNotIn("scene_sha", plain)
        self.assertIsNone(direct.source_scene(plain))
        self.assertTrue(direct.cancel(plain))
        direct.finish(plain)
        modern = self.offer()
        transformed = direct.new_request(modern, self.model, placement=PLACEMENT)
        downgraded = direct.advertise(self.session, self.generation, "Untitled", scene_import=False)
        with self.assertRaisesRegex(ValueError, "no longer import transformed"):
            direct.receive(downgraded)
        self.assertTrue(direct.cancel(transformed))
        direct.finish(transformed)

    def test_missing_or_changed_source_scene_receives_signed_refusal(self):
        offer = self.offer()
        for missing in (False, True):
            request = direct.new_request(offer, self.model, placement=PLACEMENT)
            source = Path(direct.source_scene_path(request))
            if missing:
                source.unlink()
            else:
                source.write_bytes(b"tampered source scene")
            self.assertIsNone(direct.receive(offer))
            self.assertEqual(direct.receipt(request)["status"], "refused")
            self.assertIn("Staged Layout scene rejected", direct.receipt(request)["reason"])
            self.assertIsNone(direct.receive(offer))
            self.assertFalse(direct.cancel(request))
            direct.finish(request)
        self.assertEqual(direct.pending_requests(), [])

    def test_noncanonical_source_scene_is_refused_even_with_consistent_signature_and_hash(self):
        offer = self.offer()
        request = direct.new_request(offer, self.model, placement=PLACEMENT)
        folder = Path(direct.ticket_dir(request["ticket"]))
        staged = direct.source_scene(request) + b"AddCamera 30000000\n"
        (folder / "source.lws").write_bytes(staged)
        fields = dict(request, scene_sha=wire.digest(staged))
        fields.pop("mac")
        malicious = direct._signed("request", fields)
        for path in (folder / "request.json", Path(direct._slot(self.session, "direct-request"))):
            path.unlink()
            wire.message(str(path), malicious)
        self.assertIsNone(direct.receive(offer))
        self.assertEqual(direct.receipt(malicious)["status"], "refused")
        self.assertIn("source scene changed", direct.receipt(malicious)["reason"])

    def test_setup_is_explicit_and_credential_is_stable(self):
        self.assertFalse(direct.enabled())
        with self.assertRaisesRegex(ValueError, "Set up"):
            direct.advertise(self.session, self.generation, "Untitled")
        direct.initialize()
        key = Path(direct.root()) / "trust.key"
        original = key.read_bytes()
        direct.initialize()
        self.assertEqual(key.read_bytes(), original)
        self.assertFalse(direct.enabled())
        direct.mark_enabled()
        self.assertTrue(direct.enabled())
        direct.mark_disabled()
        self.assertFalse(direct.enabled())
        self.assertEqual(key.read_bytes(), original)
        direct.mark_disabled()
        direct.mark_enabled()
        self.assertTrue(direct.enabled())
        self.edit_record(Path(direct.root()) / "enabled.json", kind="different")
        with self.assertRaises(ValueError):
            direct.enabled()

    def test_fresh_and_stale_offers_discovery_distinguishes_live_process(self):
        first = self.offer(scene="First scene")
        second = self.offer(scene="Second scene", session=wire.new_id())
        self.assertCountEqual(direct.offers(), [first, second])
        with patch.object(direct.time, "time", return_value=time.time() + wire.STALE + 2):
            self.assertEqual(direct.offers(), [])
            self.assertCountEqual(direct.running_offers(), [first, second])
        with patch.object(direct, "process_start", return_value="pid reused"):
            self.assertEqual(direct.running_offers(), [])
        direct.withdraw(self.session)
        self.assertEqual(direct.offers(), [second])

    def test_signed_request_survives_heartbeat_and_can_only_claim_once(self):
        offer = self.offer()
        request = direct.new_request(offer, self.model, client={"item": 1})
        self.assertEqual(direct.pending_requests(), [request])
        self.assertEqual(request["client"], {"item": 1})
        self.assertIsNone(direct.receipt(request))
        refreshed = self.offer()
        self.assertNotEqual(offer["seen"], refreshed["seen"])
        found, model = direct.receive(refreshed)
        self.assertEqual(found, request)
        self.assertEqual(model, self.model)
        with direct.claim(found):
            direct.authorize(found, refreshed)
            self.assertIsNone(direct.receive(refreshed))
            result = direct.reply(found, "added", target="10000000", model_sha=found["sha"])
        with self.assertRaises(ValueError):
            direct.reply(found, "added")
        self.assertEqual(direct.receipt(request), result)
        direct.finish(request)
        self.assertEqual(direct.pending_requests(), [])
        self.assertEqual(direct.completed_requests(), [request])
        self.assertIsNone(direct.receive(refreshed))
        # Replaying the exact signed request cannot reauthorize the claimed ticket.
        wire.message(direct._slot(self.session, "direct-request"), request)
        self.assertIsNone(direct.receive(refreshed))

    def test_cancel_unclaimed_and_claimed(self):
        offer = self.offer()
        first = direct.new_request(offer, self.model)
        self.assertTrue(direct.cancel(first))
        with self.assertRaisesRegex(ValueError, "cancelled"):
            direct.receive(offer)
        direct.finish(first)
        second = direct.new_request(offer, self.model)
        direct.receive(offer)
        self.assertFalse(direct.cancel(second))
        with direct.claim(second), self.assertRaisesRegex(ValueError, "cancelled"):
            direct.authorize(second, offer)

    def test_forged_offer_request_and_receipt_do_not_authorize(self):
        offer = self.offer()
        forged = dict(offer, scene="Different scene")
        with self.assertRaisesRegex(ValueError, "authentication"):
            direct.new_request(forged, self.model)
        request = direct.new_request(offer, self.model)
        slot = Path(direct._slot(self.session, "direct-request"))
        self.edit_record(slot, sha="forged")
        with self.assertRaisesRegex(ValueError, "authentication"):
            direct.receive(offer)
        slot.unlink()
        wire.message(str(slot), request)
        direct.receive(offer)
        direct.reply(request, "added", target="10000000")
        self.edit_record(Path(direct.ticket_dir(request["ticket"])) / "receipt.json", target="10000001")
        with self.assertRaisesRegex(ValueError, "authentication"):
            direct.receipt(request)

    def test_expiry_scene_switch_and_another_session_are_refused(self):
        offer = self.offer()
        request = direct.new_request(offer, self.model)
        with patch.object(direct.time, "time", return_value=time.time() + wire.EXPIRY + 1):
            with self.assertRaises(ValueError):
                direct.receive(offer)
        different_generation = self.offer(generation=wire.new_id())
        with self.assertRaisesRegex(ValueError, "another Layout scene"):
            direct.receive(different_generation)
        different_session = self.offer(session=wire.new_id())
        with self.assertRaisesRegex(ValueError, "another Layout scene"):
            direct.authorize(request, different_session)
        self.assertIsNone(direct.receive(different_session))

    def test_model_digest_and_path_are_pinned(self):
        offer = self.offer()
        request = direct.new_request(offer, self.model)
        staged = Path(direct.ticket_dir(request["ticket"])) / "model.lwo"
        self.assertEqual(staged.read_bytes(), self.model)
        staged.write_bytes(b"tampered model")
        self.assertIsNone(direct.receive(offer))
        refused = direct.receipt(request)
        self.assertEqual(refused["status"], "refused")
        self.assertIn("staged Layout model changed", refused["reason"])
        self.assertFalse(direct.cancel(request))  # The claim alone cannot prove refusal.
        self.assertEqual(direct.pending_requests(), [request])
        direct.finish(request)  # The signed refusal is the confirmation.
        self.assertEqual(direct.pending_requests(), [])
        self.assertEqual(direct.completed_requests(), [])
        with self.assertRaises(ValueError):
            direct.ticket_dir("../../other")

    def test_missing_staged_model_records_refusal_and_releases_only_after_confirmation(self):
        offer = self.offer()
        request = direct.new_request(offer, self.model)
        (Path(direct.ticket_dir(request["ticket"])) / "model.lwo").unlink()
        self.assertIsNone(direct.receive(offer))
        refused = direct.receipt(request)
        self.assertEqual(refused["status"], "refused")
        self.assertIn("Staged Layout model rejected", refused["reason"])
        self.assertIsNone(direct.receive(offer))  # A refused claim cannot be replayed.
        self.assertFalse(direct.cancel(request))
        direct.finish(request)
        self.assertEqual(direct.pending_requests(), [])
        retry = direct.new_request(offer, self.model)
        self.assertEqual(direct.receive(offer), (retry, self.model))

    def test_pending_request_blocks_duplicate_and_check_is_separate(self):
        offer = self.offer()
        request = direct.new_request(offer, self.model)
        with self.assertRaisesRegex(ValueError, "pending"):
            direct.new_request(offer, self.model)
        direct.receive(offer)  # Simulate a claimed request where the reply was lost.
        check = direct.new_check(offer, request)
        found, original = direct.receive_check(offer)
        self.assertEqual((found, original), (check, request))
        with direct.claim(found):
            direct.authorize(found, offer)
            result = direct.reply(found, "confirmed", target="10000000")
        self.assertEqual(direct.receipt(check), result)
        direct.finish(check)
        self.assertEqual(direct.pending_requests(), [request])
        direct.finish(request)
        self.assertEqual(direct.pending_requests(), [])
        self.assertEqual(direct.completed_requests(), [request])

    def test_pending_read_only_verification_can_be_explicitly_superseded(self):
        offer = self.offer()
        original = direct.new_request(offer, self.model)
        direct.receive(offer)
        check = direct.new_check(offer, original)
        self.assertEqual(direct.pending_check(offer), check)
        with patch.object(direct.time, "time", return_value=time.time() + wire.EXPIRY + 1):
            current = self.offer()
            self.assertEqual(direct.pending_check(current), check)
            direct.finish(check)
            self.assertIsNone(direct.pending_check(current))
            self.assertEqual(direct.pending_requests(), [original])
            retry = direct.new_check(current, original)
            self.assertNotEqual(retry["ticket"], check["ticket"])
            self.assertEqual(direct.receive_check(current), (retry, original))

    def test_reviewed_confirmation_after_restart_requires_expiry_evidence_and_free_claim(self):
        offer = self.offer()
        original = direct.new_request(offer, self.model)
        direct.receive(offer)
        model, shot = direct.revision_paths(original["ticket"], "")
        Path(shot).write_bytes(b"verified shot")
        new_session = wire.new_id()
        other = self.offer(scene="Reopened", session=new_session, generation=wire.new_id())
        with self.assertRaisesRegex(ValueError, "Explicitly review"):
            direct.new_check(other, original)
        with self.assertRaisesRegex(ValueError, "still active"):
            direct.review_allowed(other, original)
        direct.withdraw(offer["session"])
        with self.assertRaisesRegex(ValueError, "not expired"):
            direct.new_check(other, original, reviewed=True)
        with patch.object(direct.time, "time", return_value=time.time() + wire.EXPIRY + 1):
            other = self.offer(scene="Reopened", session=new_session, generation=other["generation"])
            with direct.claim(original), self.assertRaises(ValueError):
                direct.review_allowed(other, original)
            Path(shot).unlink()
            with self.assertRaises(ValueError):
                direct.review_allowed(other, original)
            Path(shot).write_bytes(b"verified shot")
            self.assertTrue(direct.review_allowed(other, original))
            check = direct.new_check(other, original, reviewed=True)
            self.assertIs(check["reviewed"], True)
            self.assertEqual(direct.pending_check(other), check)
            found, prior = direct.receive_check(other)
            self.assertEqual((found, prior), (check, original))
            with direct.claim(found):
                direct.authorize(found, other)
                result = direct.reply(found, "confirmed", target="10000000",
                                      model_sha=wire.digest(self.model), shot_sha=wire.digest(b"verified shot"))
            self.assertEqual(direct.receipt(check), result)
            direct.finish(check)
            direct.finish(original)
            self.assertEqual(direct.completed_requests(), [original])

    def test_reviewed_confirmation_with_added_receipt_after_scene_change_without_expiry(self):
        offer = self.offer()
        original, proof = self.verified_addition(offer)
        new_offer = self.offer(scene="Saved As", generation=wire.new_id())
        self.assertTrue(direct.review_allowed(new_offer, original))
        check = direct.new_check(new_offer, original, reviewed=True)
        self.assertEqual(direct.receive_check(new_offer), (check, original))
        direct.reply(check, "confirmed", **proof)
        direct.finish(check)
        self.assertEqual(direct.completed_requests(), [original])
        _, shot = direct.revision_paths(original["ticket"], "")
        Path(shot).write_bytes(b"modified proof")
        with self.assertRaisesRegex(ValueError, "differs from its original receipt"):
            direct.review_allowed(new_offer, original)

    def test_reviewed_confirmation_rejects_old_generation_reappearing_before_claim(self):
        offer = self.offer()
        original, proof = self.verified_addition(offer)
        direct.withdraw(offer["session"])
        other = self.offer(scene="New window", session=wire.new_id(), generation=wire.new_id())
        check = direct.new_check(other, original, reviewed=True)
        self.offer()
        with self.assertRaisesRegex(ValueError, "still active"):
            direct.receive_check(other)
        self.assertEqual(direct.pending_check(other), check)
        direct.finish(check)

    def test_reviewed_confirmation_requires_an_authenticated_original_claim(self):
        offer = self.offer()
        original = direct.new_request(offer, self.model)
        _, shot = direct.revision_paths(original["ticket"], "")
        Path(shot).write_bytes(b"verified shot")
        direct.withdraw(offer["session"])
        with patch.object(direct.time, "time", return_value=time.time() + wire.EXPIRY + 1):
            other = self.offer(session=wire.new_id(), generation=wire.new_id())
            with self.assertRaises(ValueError):
                direct.review_allowed(other, original)

    def failed_addition(self):
        original_offer = self.offer()
        original = direct.new_request(original_offer, self.model)
        direct.receive(original_offer)
        direct.reply(original, "recovery", reason="Addition outcome uncertain")
        fresh = direct.advertise(wire.new_id(), wire.new_id(), "Untitled", abandon_empty=True)
        return original_offer, original, fresh

    def test_abandon_requires_dead_process_acknowledgement_and_signed_empty_proof(self):
        original_offer, original, fresh = self.failed_addition()
        with self.assertRaisesRegex(ValueError, "still running"):
            direct.abandon_allowed(fresh, original)
        direct.withdraw(original_offer["session"])
        with self.assertRaisesRegex(ValueError, "still running"):
            direct.abandon_allowed(fresh, original)
        with patch.object(direct, "_process_dead", return_value=True):
            with self.assertRaisesRegex(ValueError, "acknowledge"):
                direct.new_abandon(fresh, original)
            with direct.claim(original), self.assertRaises(OSError):
                direct.abandon_allowed(fresh, original)
            self.assertTrue(direct.abandon_allowed(fresh, original))
            check = direct.new_abandon(fresh, original, acknowledged=True)
            self.assertEqual(direct.pending_abandon(fresh), check)
            with self.assertRaisesRegex(ValueError, "verified"):
                direct.complete_abandon(original, check)
            self.assertEqual(direct.receive_abandon(fresh), (check, original))
            self.assertIsNone(direct.receive_abandon(fresh))
            with direct.claim(check):
                direct.authorize(check, fresh)
                direct.reply(check, "empty", empty=True)
            marker = direct.complete_abandon(original, check)
            self.assertEqual(direct.abandoned(original), marker)
            self.assertEqual(direct.pending_requests(), [])
            self.assertEqual(direct.completed_requests(), [])
            self.assertEqual(direct.complete_abandon(original), marker)
            self.assertEqual(direct.receipt(original)["status"], "recovery")
            self.assertEqual(direct.receipt(check)["status"], "empty")
            self.assertEqual(Path(direct.ticket_dir(original["ticket"]), "model.lwo").read_bytes(), self.model)
            with self.assertRaisesRegex(ValueError, "explicitly abandoned"):
                direct.review_allowed(fresh, original)
            direct.finish(check)
            subsequent = direct.new_request(fresh, self.model)
            self.assertEqual(direct.receive(fresh), (subsequent, self.model))

    def test_abandon_rejects_legacy_saved_stale_and_confirmed_destinations(self):
        original_offer, original, fresh = self.failed_addition()
        with patch.object(direct, "_process_dead", return_value=True):
            legacy = self.offer(session=wire.new_id())
            saved = direct.advertise(wire.new_id(), wire.new_id(), "Saved", abandon_empty=True)
            for offer in (legacy, saved):
                with self.assertRaisesRegex(ValueError, "fresh Untitled"):
                    direct.abandon_allowed(offer, original)
            direct.advertise(fresh["session"], wire.new_id(), "Untitled", abandon_empty=True)
            with self.assertRaisesRegex(ValueError, "changed"):
                direct.abandon_allowed(fresh, original)
            fresh = direct.advertise(wire.new_id(), wire.new_id(), "Untitled", abandon_empty=True)
            check = direct.new_check(original_offer, original)
            direct.receive_check(original_offer)
            direct.reply(check, "confirmed", target="10000000", model_sha=wire.digest(self.model),
                         shot_sha=wire.digest(b"shot"))
            direct.finish(check)
            with self.assertRaisesRegex(ValueError, "already verified"):
                direct.abandon_allowed(fresh, original)

    def test_abandon_journal_survives_interruption_before_releasing_slot(self):
        _, original, fresh = self.failed_addition()
        with patch.object(direct, "_process_dead", return_value=True):
            check = direct.new_abandon(fresh, original, acknowledged=True)
            direct.receive_abandon(fresh)
            direct.reply(check, "empty", empty=True)
            with patch.object(direct, "finish", side_effect=OSError("interrupted")), self.assertRaises(OSError):
                direct.complete_abandon(original, check)
            self.assertEqual(direct.pending_requests(), [original])
            marker = direct.abandoned(original)
            direct.finish(check)
            direct.withdraw(fresh["session"])
            self.assertEqual(direct.complete_abandon(original), marker)
            self.assertEqual(direct.pending_requests(), [])
            journal = Path(direct.ticket_dir(original["ticket"]), "abandoned.json")
            self.edit_record(journal, proof_mac="0" * 64)
            with self.assertRaisesRegex(ValueError, "authentication failed"):
                direct.abandoned(original)

    def test_abandon_rejects_changed_or_unsuccessful_blank_proof(self):
        _, original, fresh = self.failed_addition()
        with patch.object(direct, "_process_dead", return_value=True):
            check = direct.new_abandon(fresh, original, acknowledged=True)
            direct.receive_abandon(fresh)
            direct.reply(check, "recovery", reason="Scene contains objects")
            with self.assertRaisesRegex(ValueError, "verified"):
                direct.complete_abandon(original, check)
            direct.finish(check)
            proof = direct.new_abandon(fresh, original, acknowledged=True)
            direct.receive_abandon(fresh)
            direct.reply(proof, "empty", empty=True)
            direct.advertise(fresh["session"], wire.new_id(), "Untitled", abandon_empty=True)
            with self.assertRaisesRegex(ValueError, "another Layout scene"):
                direct.complete_abandon(original, proof)
            self.assertIsNone(direct.abandoned(original))
            self.assertEqual(direct.pending_requests(), [original])

    def test_abandon_rejects_unverified_failure_or_racing_confirmation(self):
        offer = self.offer()
        original = direct.new_request(offer, self.model)
        direct.receive(offer)
        fresh = direct.advertise(wire.new_id(), wire.new_id(), "Untitled", abandon_empty=True)
        with patch.object(direct, "_process_dead", return_value=True):
            with self.assertRaisesRegex(ValueError, "signed failed"):
                direct.abandon_allowed(fresh, original)
            direct.reply(original, "recovery", reason="Addition uncertain")
            check = direct.new_check(offer, original)
            direct.receive_check(offer)
            empty = direct.new_abandon(fresh, original, acknowledged=True)
            direct.receive_abandon(fresh)
            direct.reply(empty, "empty", empty=True)
            with direct.claim(check), self.assertRaises(OSError):
                direct.complete_abandon(original, empty)
            with self.assertRaisesRegex(ValueError, "confirmation is still pending"):
                direct.complete_abandon(original, empty)
            with direct.claim(check):
                direct.finish(check)  # A timed-out client can release its slot while Layout still reads.
                with self.assertRaises(OSError):
                    direct.complete_abandon(original, empty)
            self.assertEqual(direct.complete_abandon(original, empty), direct.abandoned(original))

    def verified_addition(self, original_offer=None, drop_reply=False):
        offer = original_offer or self.offer()
        original = direct.new_request(offer, self.model)
        direct.receive(offer)
        model, shot = direct.revision_paths(original["ticket"], "")
        Path(shot).write_bytes(b"first scene")
        proof = dict(target="10000000", model_sha=wire.digest(self.model),
                     shot_sha=wire.digest(Path(shot).read_bytes()))
        if drop_reply:
            check = direct.new_check(offer, original)
            direct.receive_check(offer)
            direct.reply(check, "confirmed", **proof)
            direct.finish(check)
        else:
            direct.reply(original, "added", **proof)
        direct.finish(original)
        return original, proof

    def test_adopt_first_revision_in_explicit_new_session_and_replay(self):
        original, proof = self.verified_addition()
        new_offer = self.offer(scene="Reopened", session=wire.new_id(), generation=wire.new_id())
        adopt = direct.new_adopt(new_offer, original["ticket"], None, **proof)
        self.assertEqual(adopt["revision"], "")
        self.assertEqual(direct.pending_adopt(new_offer), adopt)
        self.assertIsNone(direct.receive_adopt(self.offer()))
        self.assertEqual(direct.receive_adopt(new_offer), adopt)
        self.assertIsNone(direct.receive_adopt(new_offer))
        with direct.claim(adopt):
            direct.authorize(adopt, new_offer)
            reply = direct.reply(adopt, "adopted", **proof)
        self.assertEqual(direct.receipt(adopt), reply)
        direct.finish(adopt)
        self.assertIsNone(direct.pending_adopt(new_offer))
        wire.message(direct._slot(new_offer["session"], "direct-adopt"), adopt)
        self.assertIsNone(direct.receive_adopt(new_offer))

    def test_adopt_later_revision_proven_by_confirmed_original_without_reply(self):
        original, proof = self.verified_addition(drop_reply=True)
        revision = wire.new_id()
        model, shot = direct.revision_paths(original["ticket"], revision)
        Path(model).write_bytes(b"revised prop")
        Path(shot).write_bytes(b"revised shot")
        self.assertEqual(Path(model).name, "model-op-" + revision + ".lwo")
        self.assertEqual(Path(shot).name, "verified-op-" + revision + ".lws")
        revised = dict(target=proof["target"], model_sha=wire.digest(b"revised prop"),
                       shot_sha=wire.digest(b"revised shot"))
        offer = self.offer(generation=wire.new_id())
        adopt = direct.new_adopt(offer, original["ticket"], revision, **revised)
        self.assertEqual(direct.receive_adopt(offer), adopt)
        with direct.claim(adopt):
            direct.authorize(adopt, offer)
            Path(model).write_bytes(b"modified during verification")
            with self.assertRaisesRegex(ValueError, "revision changed"):
                direct.authorize(adopt, offer)

    def test_adopt_refuses_forgery_wrong_target_revision_and_unverified_original(self):
        offer = self.offer()
        unverified = direct.new_request(offer, self.model)
        with self.assertRaisesRegex(ValueError, "addition is not verified"):
            direct.new_adopt(offer, unverified["ticket"], "", "10000000", "a" * 64, "b" * 64)
        self.assertTrue(direct.cancel(unverified))
        direct.finish(unverified)
        original, proof = self.verified_addition()
        for altered in (dict(proof, target="10000001"), dict(proof, model_sha="a" * 64),
                        dict(proof, target="../outside"), dict(proof, shot_sha="invalid")):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                direct.new_adopt(offer, original["ticket"], "", **altered)
        for revision in ("../../escape", wire.new_id()):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                direct.new_adopt(offer, original["ticket"], revision, **proof)
        adopt = direct.new_adopt(offer, original["ticket"], "", **proof)
        slot = Path(direct._slot(offer["session"], "direct-adopt"))
        self.edit_record(slot, target="10000001")
        with self.assertRaisesRegex(ValueError, "authentication"):
            direct.receive_adopt(offer)
        slot.unlink()
        wire.message(str(slot), adopt)
        self.assertEqual(direct.receive_adopt(offer), adopt)

    def test_expired_or_previous_generation_adopt_can_only_be_released(self):
        offer = self.offer()
        original, proof = self.verified_addition(offer)
        adopt = direct.new_adopt(offer, original["ticket"], "", **proof)
        switched = self.offer(generation=wire.new_id())
        self.assertEqual(direct.pending_adopt(switched), adopt)
        with self.assertRaisesRegex(ValueError, "another Layout scene"):
            direct.receive_adopt(switched)
        direct.finish(adopt)
        self.assertIsNone(direct.pending_adopt(switched))
        adopt = direct.new_adopt(switched, original["ticket"], "", **proof)
        with patch.object(direct.time, "time", return_value=time.time() + wire.EXPIRY + 1):
            current = self.offer(generation=switched["generation"])
            self.assertEqual(direct.pending_adopt(current), adopt)
            with self.assertRaisesRegex(ValueError, "expired"):
                direct.receive_adopt(current)

    @unittest.skipIf(os.name == "nt", "POSIX privacy permissions")
    def test_private_root_and_credential_refuse_redirects_or_permissive_modes(self):
        direct.initialize()
        key = Path(direct.root()) / "trust.key"
        key.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "credential is not private"):
            direct.initialize()
        key.chmod(0o600)
        Path(direct.root()).chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private local"):
            direct.root()


if __name__ == "__main__":
    unittest.main()
