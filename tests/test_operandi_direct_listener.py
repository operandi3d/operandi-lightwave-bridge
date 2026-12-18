"""Failures before a Layout addition always receive a signed refusal."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_live_mesh import _prop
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
