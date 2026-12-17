"""Layout side of one explicit, local, single-prop connection."""
from __future__ import absolute_import
import os
import time
try:
    from thread import get_ident
except ImportError:
    from _thread import get_ident

import operandi_wire as wire
import operandi_apply as apply
import operandi_pulse as pulse


def remove(name):
    try:
        os.unlink(name)
    except OSError:
        pass


class Listener(object):
    def __init__(self, lw):
        self.lw = lw
        self.thread = get_ident()
        self.pulse = None
        self.busy = False
        self.active = False
        self.closed = False
        self.boundaries = frozenset(getattr(lw, field) for field in (
            "LWEVNT_NOTIFY_SCENE_CLEAR_STARTING", "LWEVNT_NOTIFY_SCENE_LOAD_STARTING",
            "LWEVNT_NOTIFY_ITEM_REMOVING", "LWEVNT_NOTIFY_ITEM_ADDED",
            "LWEVNT_NOTIFY_RENDER_STARTING"))
        self.touched = 0
        self.registered = lambda: True

    def notice(self, code):
        # Never do I/O or issue commands from an SDK notification. A new
        # scene (even the same path) needs an explicit new connection.
        # ReplaceWithObject may report its own item events. A load or a
        # render during a snapshot always invalidates the request.
        if code in self.boundaries and (not self.busy or code in (
                self.lw.LWEVNT_NOTIFY_SCENE_CLEAR_STARTING, self.lw.LWEVNT_NOTIFY_SCENE_LOAD_STARTING,
                self.lw.LWEVNT_NOTIFY_RENDER_STARTING)):
            self.closed = True

    def offer(self, shot, model):
        key = wire.new_id()
        self.card = wire.invite(key, shot, model, self.target, self.active_shot, self.session)
        self.shot, self.model = shot, model
        self.ad = wire.path(key, "listen")
        self.request = wire.path(key, "request")
        wire.message(self.ad, self.card)
        self.active = True

    def connect(self):
        self.stop()
        chosen = apply.selected(self.lw)
        if len(chosen) != 1 or not chosen[0].startswith("1"):
            raise ValueError("Select a single linked model in the saved shot")
        self.target = chosen[0]
        self.active_shot = apply.source(self.lw.LWSceneInfo().filename, ".lws")
        model = apply.current(self.lw, self.target)
        if not apply.same(os.path.dirname(self.active_shot), os.path.dirname(model)):
            raise ValueError("Keep the shot and object in the same directory")
        self.closed = False
        self.session = wire.new_id()
        self.offer(self.active_shot, model)
        try:
            self.pulse = pulse.start(self.tick)
        except Exception:
            self.stop()
            raise
        return self.active_shot, model

    def stop(self):
        self.closed = True
        if self.active:
            remove(self.ad)
        self.active = False
        if self.pulse is not None:
            self.pulse.stop()
            self.pulse = None

    def valid(self):
        if self.closed or not self.registered() or self.thread != get_ident() or self.lw.LWSceneInfo().loadInProgress:
            return False
        return apply.same(apply.source(self.lw.LWSceneInfo().filename, ".lws"), self.active_shot)

    def check(self, request):
        wire.check_deadline(request)
        if (not self.valid() or request["invite"] != self.card
                or self.card != wire.invite(self.card["key"], self.shot, self.model,
                                            self.target, self.active_shot, self.session)
                or not apply.same(apply.current(self.lw, self.target), self.model)
                or os.path.lexists(wire.path(request["ticket"], "cancel"))):
            raise ValueError("Connection or linked files changed. Check the shot and reconnect")

    def receive(self):
        request = wire.load(self.request)
        ticket = wire.token(request["ticket"])
        reply = wire.path(ticket, "reply")
        # Claim once. A late reply or a retry cannot perform the same edit twice.
        wire.message(wire.path(ticket, "claimed"), dict(version=1, ticket=ticket))
        remove(self.ad)
        self.active = False
        report = dict(version=1, ticket=ticket, key=self.card["key"])
        try:
            self.check(request)
            staged = wire.read(wire.path(ticket, "model"))
            if wire.digest(staged) != request["sha"]:
                raise ValueError("The staged update changed")
            change = apply.Update(self.lw, self.active_shot, self.model, self.target, ticket, self.valid)
            model_sha, shot_sha = change.apply(staged, lambda: self.check(request))
        except Exception as error:
            report.update(status="recovery" if isinstance(error, apply.RestoreError) else "refused",
                          reason=str(error))
            wire.message(reply, report)
            if not isinstance(error, apply.RestoreError) and self.valid():
                self.offer(self.shot, self.model)
            return
        report.update(status="updated", model_sha=model_sha, shot_sha=shot_sha)
        # Keep an independent receipt if notification is interrupted. Expose
        # the next one-use invitation before waking the Operandi client.
        wire.message(wire.path(ticket, "verified"), report)
        self.offer(change.after, change.new)
        wire.message(reply, report)

    def tick(self):
        if self.busy:
            return True
        self.busy = True
        try:
            if not self.valid():
                self.stop()
                return False
            if os.path.lexists(self.request):
                self.receive()
            elif time.time() - self.touched >= 1:
                if os.path.islink(self.ad):
                    raise ValueError("Connection record was redirected")
                os.utime(self.ad, None)
                self.touched = time.time()
            if not self.active:
                self.stop()
            return self.active
        except Exception:
            self.stop()
            return False
        finally:
            self.busy = False
