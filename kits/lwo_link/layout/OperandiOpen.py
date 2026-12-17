"""Layout 2025 PCore companion. Register this file with Add Plug-ins."""
from __future__ import absolute_import
import os
import sys
import lwsdk

__author__ = "Operandi"
__version__ = "0.3.1"
__date__ = "2026-12-17"
__lwver__ = "2025"
__plugindesc__ = "Receive an explicit model update on one selected prop"
__pluginname__ = "OperandiOpenWatch"

STATE = "_operandi_open_2025"
PENDING = STATE + "_pending"


def _modules():
    # Layout's embedded interpreter need not have the kit on its path.
    folder = os.path.dirname(os.path.realpath(__file__))
    sys.path.insert(0, folder)
    try:
        import operandi_inbox
        return operandi_inbox
    finally:
        del sys.path[0]


class OperandiOpenWatch(lwsdk.IMaster):
    def __init__(self, context):
        super(OperandiOpenWatch, self).__init__()
        self.type = lwsdk.LWMAST_LAYOUT
        self.listener = vars(sys).pop(PENDING, None)
        self.state = getattr(sys, STATE, [])
        self.state.append(self)
        setattr(sys, STATE, self.state)

    def flags(self):
        return lwsdk.LWMASTF_LAYOUT | lwsdk.LWMASTF_RECEIVE_NOTIFICATIONS

    def event(self, access):
        if self.listener is not None:
            self.listener.notice(int(access.eventCode))
        return 0.0

    def inst_release(self, *args):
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
        lwsdk.LWMessageFuncs().info("Disconnected from Operandi", "The open shot is unchanged.")
        return lwsdk.AFUNC_OK


def _tag(name):
    return [(name, lwsdk.SRVTAG_USERNAME | lwsdk.LANGID_USENGLISH)]


ServerRecord = {
    lwsdk.MasterFactory(__pluginname__, OperandiOpenWatch): _tag("Operandi Open Shot"),
    lwsdk.GenericFactory("OperandiConnect", OperandiConnect): _tag("Operandi Connect"),
    lwsdk.GenericFactory("OperandiDisconnect", OperandiDisconnect): _tag("Operandi Disconnect"),
}
