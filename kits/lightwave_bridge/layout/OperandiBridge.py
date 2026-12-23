"""Operandi Bridge for LightWave Layout 2025.

Add this file once with Utilities > Add Plugins. Then choose Operandi
Bridge (Utilities > Plugins > Additional) once per Layout session: Layout
then takes the meshes Operandi sends and reloads them when Operandi says
they changed.

Operandi writes requests into ~/.operandi/lightwave-bridge/inbox and this
plug-in answers each in ../outbox under the same name (the kit's
messages.py has the same rules). Requests:
  {"action": "add", "objects": [paths]}     load each object, or reload it
                                            where an item already uses it
  {"action": "update", "objects": [paths]}  reload each object into every
                                            item that uses it
Reloading uses ReplaceWithObject on the item, which keeps the item, its
motion and its place in the scene, whatever the new geometry.
"""
from __future__ import absolute_import
import json
import os
import sys
import lwsdk

__author__ = "Operandi"
__version__ = "0.1.0"
__lwver__ = "2025"
__plugindesc__ = "Take meshes from Operandi and keep them up to date"
__pluginname__ = "OperandiBridgeMaster"

VERSION = 1
POLL_MS = 300
STATE = "_operandi_bridge"


def _root():
    return os.environ.get("OPERANDI_LIGHTWAVE_BRIDGE") or os.path.join(
        os.path.expanduser("~"), ".operandi", "lightwave-bridge")


def _pulse():
    # Layout's interpreter need not have this folder on its path.
    folder = os.path.dirname(os.path.realpath(__file__))
    sys.path.insert(0, folder)
    try:
        import operandi_pulse
        return operandi_pulse
    finally:
        del sys.path[0]


def _same(a, b):
    def norm(p):
        return os.path.normcase(os.path.normpath(p.replace("\\", "/")))
    if os.path.isabs(a) and os.path.isabs(b):
        return norm(a) == norm(b)
    # Layout can keep a path relative to its content folder.
    return norm(a).endswith(norm(os.path.basename(b)))


def _command(line):
    if lwsdk.command(str(line)) != 1:
        raise ValueError("Layout refused: " + line.split(" ", 1)[0])


def _key(item):
    return "%08x" % int(item)


def _selected():
    return [_key(i) for i in lwsdk.LWInterfaceInfo().selected_items()]


def _items_using(path):
    info, objects = lwsdk.LWItemInfo(), lwsdk.LWObjectInfo()
    found = []
    item = info.first(lwsdk.LWI_OBJECT, None)
    while item:
        name = objects.filename(item)
        if name and _same(name, path):
            found.append(_key(item))
        item = info.next(item)
    return found


def _restore(previous):
    if _selected() == previous:
        return
    if previous:
        _command("SelectItem " + previous[0])
        for key in previous[1:]:
            _command("AddToSelection " + key)
    else:
        for key in _selected():
            _command("RemoveFromSelection " + key)


def _reload(keys, path):
    previous = _selected()
    try:
        for key in keys:
            _command("SelectItem " + key)
            _command("ReplaceWithObject " + path.replace("\\", "/"))
    finally:
        _restore(previous)


def handle(request):
    """Carry out one request. Returns the text Operandi shows."""
    if request.get("version") != VERSION:
        raise ValueError("This Operandi Bridge is a different version from the kit. "
                         "Add the kit's OperandiBridge.py to Layout again")
    action = request.get("action")
    added = updated = missing = 0
    for path in request.get("objects") or []:
        if not os.path.isfile(path):
            raise ValueError("Can't find " + path)
        keys = _items_using(path)
        if keys:
            _reload(keys, path)
            updated += 1
        elif action == "add":
            _command("LoadObject " + path.replace("\\", "/"))
            added += 1
        else:
            missing += 1
    parts = []
    if added:
        parts.append("added %d" % added)
    if updated:
        parts.append("updated %d" % updated)
    if missing:
        parts.append("%d not in this Layout scene (Send to Layout adds them)" % missing)
    return "Layout: " + (", ".join(parts) or "nothing to do")


def _reply(name, ok, message):
    folder = os.path.join(_root(), "outbox")
    if not os.path.isdir(folder):
        os.makedirs(folder)
    temp = os.path.join(folder, name + ".tmp")
    with open(temp, "w") as stream:
        json.dump({"ok": ok, "message": message}, stream)
    final = os.path.join(folder, name + ".json")
    if os.path.exists(final):
        os.remove(final)
    os.rename(temp, final)


def poll():
    """Take every waiting request, oldest first."""
    folder = os.path.join(_root(), "inbox")
    if not os.path.isdir(folder):
        return True
    for entry in sorted(os.listdir(folder)):
        if not entry.endswith(".json"):
            continue
        path = os.path.join(folder, entry)
        name = entry[:-5]
        try:
            with open(path) as stream:
                request = json.load(stream)
            os.remove(path)
        except (IOError, OSError, ValueError):
            continue  # being written, or already taken
        try:
            _reply(name, True, handle(request))
        except Exception as error:
            _reply(name, False, "Layout: " + str(error))
    return True


class OperandiBridgeMaster(lwsdk.IMaster):
    def __init__(self, context):
        super(OperandiBridgeMaster, self).__init__()
        self.pulse = _pulse().start(self._tick, POLL_MS)
        setattr(sys, STATE, self)

    def _tick(self):
        try:
            return poll()
        except Exception:
            return True  # keep listening; the next tick tries again

    def flags(self):
        return lwsdk.LWMASTF_LAYOUT

    def event(self, access):
        return 0.0

    def inst_release(self, *args):
        if self.pulse is not None:
            self.pulse.stop()
            self.pulse = None
        if getattr(sys, STATE, None) is self:
            delattr(sys, STATE)
        return super(OperandiBridgeMaster, self).inst_release(*args)


class OperandiBridge(lwsdk.IGeneric):
    """Start listening for Operandi in this Layout session."""

    def __init__(self, context):
        super(OperandiBridge, self).__init__()

    def process(self, ga):
        if getattr(sys, STATE, None) is None:
            if lwsdk.command("ActivateMasterUnique " + __pluginname__) != 1:
                lwsdk.LWMessageFuncs().error("Could not start Operandi Bridge", "")
                return lwsdk.AFUNC_OK
        lwsdk.LWMessageFuncs().info("Operandi Bridge is on",
                                    "Meshes you send from Operandi appear here.")
        return lwsdk.AFUNC_OK


def _tag(name):
    return [(name, lwsdk.SRVTAG_USERNAME | lwsdk.LANGID_USENGLISH)]


ServerRecord = {
    lwsdk.MasterFactory(__pluginname__, OperandiBridgeMaster): _tag("Operandi Bridge Listener"),
    lwsdk.GenericFactory("OperandiBridge", OperandiBridge): _tag("Operandi Bridge"),
}
