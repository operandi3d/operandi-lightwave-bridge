"""Explicitly reconnect an accepted private revision in a new scene generation."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_live_mesh import _POINTS, _prop
from test_operandi_direct_apply import FakeLayout, NEW, CAMERA
import operandi_direct_adopt as adopt
import operandi_direct_apply as addition
import operandi_direct_wire as direct_wire
import operandi_wire as wire


class AdoptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)
        replace = patch.object(wire, "inbox", return_value=str(inbox))
        replace.start()
        self.addCleanup(replace.stop)
        direct_wire.initialize()
        named = str(self.root / "Initial Scene.lws")
        first = direct_wire.advertise(wire.new_id(), wire.new_id(), named)
        original = direct_wire.new_request(first, _prop())
        received, staged = direct_wire.receive(first)
        self.assertEqual(original, received)
        self.layout = FakeLayout(scene=named)
        folder = direct_wire.ticket_dir(original["ticket"])
        with direct_wire.claim(original):
            target, shot_sha, model_sha = addition.Addition(self.layout, folder, lambda: True).apply(
                staged, lambda: direct_wire.authorize(original, first))
            direct_wire.reply(original, "added", target=target, shot_sha=shot_sha, model_sha=model_sha)
        direct_wire.finish(original)
        direct_wire.withdraw(first["session"])
        self.offer = direct_wire.advertise(wire.new_id(), wire.new_id(), "Reopened scene")
        self.request = direct_wire.new_adopt(self.offer, original["ticket"], "", target, model_sha, shot_sha)
        self.assertEqual(direct_wire.receive_adopt(self.offer), self.request)
        self.listener = Mock(lw=self.layout)
        self.listener.valid.return_value = True
        self.listener._authorize.side_effect = lambda req: direct_wire.authorize(req, self.offer)

    def test_verified_reconnection_preserves_current_camera_edit(self):
        self.layout.camera = b"42"
        prior = self.layout.snapshot()
        adopt.check(self.listener, self.request)
        accepted = direct_wire.receipt(self.request)
        self.assertEqual(accepted["status"], "adopted")
        self.assertEqual(accepted["target"], "%08x" % NEW)
        self.assertEqual(self.layout.snapshot(), prior)
        self.assertEqual(self.layout.selected, CAMERA)
        self.listener.on_added.assert_called_once()

    def test_divergent_live_mesh_cannot_reconnect(self):
        self.layout.live[NEW] = _prop(points=_POINTS[:-1] + ((2, 3, 0),))
        adopt.check(self.listener, self.request)
        self.assertEqual(direct_wire.receipt(self.request)["status"], "refused")
        self.assertEqual(self.layout.selected, CAMERA)
        self.listener.on_added.assert_not_called()
