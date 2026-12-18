"""Layout 2025 PCore companion. Register this file with Add Plug-ins."""
from __future__ import absolute_import
import os
import sys
import lwsdk

__author__ = "Operandi"
__version__ = "0.4.0"
__date__ = "2026-12-17"
__lwver__ = "2025"
__plugindesc__ = "Receive explicit model sends and updates from Operandi"
__pluginname__ = "OperandiOpenWatch"

STATE = "_operandi_open_2025"
PENDING = STATE + "_pending"
ENABLE = STATE + "_enable"


def _modules():
    # Layout's embedded interpreter need not have the kit on its path.
    folder = os.path.dirname(os.path.realpath(__file__))
    sys.path.insert(0, folder)
    try:
        import operandi_inbox
        return operandi_inbox
    finally:
        del sys.path[0]


def _direct_modules():
    folder = os.path.dirname(os.path.realpath(__file__))
    sys.path.insert(0, folder)
    try:
        import operandi_direct_listener
        import operandi_direct_wire
        return operandi_direct_listener, operandi_direct_wire
    finally:
        del sys.path[0]


class OperandiOpenWatch(lwsdk.IMaster):
    def __init__(self, context):
        super(OperandiOpenWatch, self).__init__()
        self.type = lwsdk.LWMAST_LAYOUT
        self.listener = vars(sys).pop(PENDING, None)
        self.direct = None
        self.direct_links = {}
        self.enable_requested = vars(sys).pop(ENABLE, False)
        self.state = getattr(sys, STATE, [])
        self.state.append(self)
        setattr(sys, STATE, self.state)

    def flags(self):
        return lwsdk.LWMASTF_LAYOUT | lwsdk.LWMASTF_RECEIVE_NOTIFICATIONS

    def event(self, access):
        if self.direct is None:
            try:
                if _modules().pulse.preview_supported():
                    modules, wire = _direct_modules()
                    if self.enable_requested or wire.enabled():
                        self.start_direct()
            except Exception:
                # The direct receiver can be unavailable without affecting
                # Layout's own scene loading or the legacy receiver.
                pass
        if self.direct is not None:
            self.direct.notice(int(access.eventCode))
        for listener in list(self.direct_links.values()):
            listener.notice(int(access.eventCode))
        if self.listener is not None:
            self.listener.notice(int(access.eventCode))
        return 0.0

    def start_direct(self):
        if self.direct is not None and not self.direct.closed:
            return
        if len(getattr(sys, STATE, [])) != 1:
            raise ValueError("Keep only one Operandi Open Shot Master in Layout")
        modules, wire = _direct_modules()
        listener = modules.DirectListener(lwsdk, self.on_added)
        listener.start()
        self.direct = listener
        wire.mark_enabled()
        self.enable_requested = False

    def on_added(self, shot, model, target):
        direct = self.direct
        generation = direct.generation
        prior = self.direct_links.pop(target, None)
        if prior is not None:
            prior.stop()
        listener = _modules().Listener(lwsdk)
        listener.connect_private(shot, model, target, direct.session, generation,
                                 lambda: (self.direct is direct and direct.valid()
                                          and direct.generation == generation),
                                 direct.scene_name())
        self.direct_links[target] = listener

    def inst_release(self, *args):
        if self.direct is not None:
            self.direct.stop()
        for listener in self.direct_links.values():
            listener.stop()
        self.direct_links.clear()
        if self.listener is not None:
            self.listener.stop()
        if self in self.state:
            self.state.remove(self)
        return super(OperandiOpenWatch, self).inst_release(*args)


def _connect():
    if not _modules().pulse.preview_supported():
        raise ValueError("Open-shot preview requires Layout 2025.0.5 on Mac. Use Send to New Revision")
    watchers = getattr(sys, STATE, [])
    if len(watchers) > 1:
        raise ValueError("Keep only one Operandi Open Shot Master in Layout")
    if watchers:
        watcher = watchers[0]
        if watcher.listener is None:
            watcher.listener = _modules().Listener(lwsdk)
        shot, model = watcher.listener.connect()
        return shot, model, watcher.listener.session

    # ActivateMasterUnique can finish after the generic has returned. Pin
    # the current selection now, but require the Master before the first tick.
    pending = vars(sys).pop(PENDING, None)
    if pending is not None:
        pending.stop()
    listener = _modules().Listener(lwsdk)
    shot, model = listener.connect()
    setattr(sys, PENDING, listener)
    listener.registered = lambda: any(w.listener is listener for w in getattr(sys, STATE, []))
    if lwsdk.command("ActivateMasterUnique " + __pluginname__) != 1:
        listener.stop()
        raise ValueError("Could not start the Operandi Open Shot Master")
    return shot, model, listener.session


class OperandiConnect(lwsdk.IGeneric):
    def __init__(self, context):
        super(OperandiConnect, self).__init__()

    def process(self, access):
        try:
            shot, model, session = _connect()
            title = "Operandi window " + session[:8].upper()
            lwsdk.LWMessageFuncs().info(title, shot + "\n" + model)
        except Exception as error:
            lwsdk.LWMessageFuncs().error("Could not connect", str(error))
        return lwsdk.AFUNC_OK


class OperandiDisconnect(lwsdk.IGeneric):
    def __init__(self, context):
        super(OperandiDisconnect, self).__init__()

    def process(self, access):
        pending = vars(sys).pop(PENDING, None)
        if pending is not None:
            pending.stop()
        for watcher in getattr(sys, STATE, []):
            if watcher.listener is not None:
                watcher.listener.stop()
            if watcher.direct is not None:
                watcher.direct.stop()
                watcher.direct = None
            for listener in watcher.direct_links.values():
                listener.stop()
            watcher.direct_links.clear()
            watcher.enable_requested = False
        try:
            _direct_modules()[1].mark_disabled()
        except (IOError, OSError, ValueError):
            pass
        lwsdk.LWMessageFuncs().info("Disconnected from Operandi", "The open shot is unchanged.")
        return lwsdk.AFUNC_OK


class OperandiEnableSend(lwsdk.IGeneric):
    def __init__(self, context):
        super(OperandiEnableSend, self).__init__()

    def process(self, access):
        try:
            if not _modules().pulse.preview_supported():
                raise ValueError("Send to Layout requires Layout 2025.0.5 on Mac")
            _, wire = _direct_modules()
            wire.initialize()
            watchers = getattr(sys, STATE, [])
            if len(watchers) > 1:
                raise ValueError("Keep only one Operandi Open Shot Master in Layout")
            if watchers:
                watchers[0].start_direct()
            else:
                setattr(sys, ENABLE, True)
                if lwsdk.command("ActivateMasterUnique " + __pluginname__) != 1:
                    raise ValueError("Could not start the Operandi Open Shot Master")
            lwsdk.LWMessageFuncs().info("Send to Layout enabled", "Return to Operandi and send a model.")
        except Exception as error:
            lwsdk.LWMessageFuncs().error("Could not enable Send to Layout", str(error))
        return lwsdk.AFUNC_OK


def _tag(name):
    return [(name, lwsdk.SRVTAG_USERNAME | lwsdk.LANGID_USENGLISH)]


ServerRecord = {
    lwsdk.MasterFactory(__pluginname__, OperandiOpenWatch): _tag("Operandi Open Shot"),
    lwsdk.GenericFactory("OperandiConnect", OperandiConnect): _tag("Operandi Connect"),
    lwsdk.GenericFactory("OperandiDisconnect", OperandiDisconnect): _tag("Operandi Disconnect"),
    lwsdk.GenericFactory("OperandiEnableSend", OperandiEnableSend): _tag("Operandi Enable Send to Layout"),
}
