"""Advertise the active Layout document and receive explicit first sends."""
from __future__ import absolute_import
import os
import time
try:
    from thread import get_ident
except ImportError:
    from _thread import get_ident

import operandi_direct_apply as addition
import operandi_direct_adopt as adopt
import operandi_direct_wire as wire
import operandi_pulse as pulse
import operandi_wire as base


class DirectListener(object):
    def __init__(self, lw, on_added):
        self.lw, self.on_added = lw, on_added
        self.session, self.generation = base.new_id(), base.new_id()
        self.thread = get_ident()
        self.timer = None
        self.closed = True
        self.busy = False
        self.invalidated = False
        self.active = None
        self.offer = None
        self.boundaries = frozenset(getattr(lw, field) for field in (
            "LWEVNT_NOTIFY_SCENE_CLEAR_STARTING", "LWEVNT_NOTIFY_SCENE_LOAD_STARTING",
            "LWEVNT_NOTIFY_RENDER_STARTING"))

    def scene_name(self):
        return self.active if self.active else "Untitled"

    def start(self):
        if self.timer is not None:
            raise ValueError("The Send to Layout companion is already running")
        if not pulse.preview_supported():
            raise ValueError("Direct Send requires Layout 2025.0.5 on Mac")
        self.closed = False
        self.active = addition.scene_name(self.lw)
        self.timer = pulse.start(self.tick)

    def stop(self):
        self.closed = True
        if self.timer is not None:
            self.timer.stop()
            self.timer = None
        if self.offer is not None:
            wire.withdraw(self.session)
            self.offer = None

    def notice(self, code):
        # Event callbacks can be reentrant. Only mark the boundary here;
        # publishing and commands run exclusively on the normal UI timer.
        if code in self.boundaries:
            self.invalidated = True

    def valid(self):
        return (not self.closed and not self.invalidated and get_ident() == self.thread
                and wire.enabled()
                and not self.lw.LWSceneInfo().loadInProgress
                and addition.scene_name(self.lw) == self.active)

    def _refresh(self):
        current = addition.scene_name(self.lw)
        if current != self.active or self.invalidated:
            self.generation = base.new_id()
            self.active = current
            self.invalidated = False
            self.offer = None
        if self.offer is None or time.time() - self.offer["seen"] >= 1:
            self.offer = wire.advertise(self.session, self.generation, self.scene_name())

    def _authorize(self, request):
        if not self.valid():
            raise ValueError("The intended Layout scene changed")
        wire.authorize(request, self.offer)

    def _add(self, request, staged):
        folder = wire.ticket_dir(request["ticket"])
        with wire.claim(request):
            change = None
            try:
                change = addition.Addition(self.lw, folder, self.valid)
                target, shot_sha, model_sha = change.apply(staged, lambda: self._authorize(request))
                self.on_added(change.after, change.model, target)
            except Exception as error:
                status = "recovery" if change is not None and change.changed else "refused"
                wire.reply(request, status, reason=str(error))
                return
            wire.reply(request, "added", target=target, shot_sha=shot_sha, model_sha=model_sha)

    def _check(self, request, original):
        folder = wire.ticket_dir(original["ticket"])
        with wire.claim(request):
            try:
                self._authorize(request)
                model = os.path.join(folder, "model.lwo")
                shot = os.path.join(folder, "verified.lws")
                # The durable verified snapshot can prove the added identity
                # even if the first receipt notification was interrupted.
                raw = base.read(shot)
                refs = [addition._LOAD.match(line) for _, line in addition._top_level(raw)]
                keys = [match.group(4).decode("ascii") for match in refs if match
                        and match.group(6).decode("utf-8") == model]
                if len(keys) != 1 or base.digest(base.read(model)) != original["sha"]:
                    raise ValueError("The verified addition evidence changed")
                target, shot_sha, model_sha = addition.verify_current(self.lw, folder, keys[0], self.valid)
                self._authorize(request)
                self.on_added(shot, model, target)
            except Exception as error:
                wire.reply(request, "recovery", reason=str(error))
                return
            wire.reply(request, "confirmed", target=target, shot_sha=shot_sha, model_sha=model_sha)

    def tick(self):
        if self.closed:
            return False
        if self.busy:
            return True
        self.busy = True
        try:
            if not wire.enabled():
                self.stop()
                return False
            if self.lw.LWSceneInfo().loadInProgress:
                return True
            self._refresh()
            if not self.valid():
                return True
            result = wire.receive(self.offer)
            if result:
                self._add(*result)
            else:
                checked = wire.receive_check(self.offer)
                if checked:
                    self._check(*checked)
                else:
                    request = wire.receive_adopt(self.offer)
                    if request:
                        adopt.check(self, request)
            return True
        except (ValueError, IOError, OSError, KeyError, TypeError):
            # A stale, malformed, cancelled or unauthenticated request must
            # never issue a Layout command. Continue to advertise the current
            # live window so the client can report or reconcile the conflict.
            return True
        finally:
            self.busy = False
