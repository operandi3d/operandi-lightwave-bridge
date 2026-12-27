"""LightWave Bridge kit: send meshes to Layout and keep them up to date
(bridge.py does the work, messages.py carries it to Layout)."""
from . import bridge, messages

KIT = "lightwave_bridge"
PANEL = KIT + ".bridge"
TICK_SECONDS = 1.0
NOT_RUNNING = ("Layout hasn't picked this up. In Layout, run Generic_OperandiBridge "
               "in Utilities > Command Input.")

_auto = None
_timer = None
_changes = None
_shown = None


def _status(host, text, log=True):
    """The panel's status line. log=False for a line that only counts up
    (Layout's loading time), so the Script Console gets it once."""
    host.panel_set(PANEL, "status", text)
    if log:
        print(text)


def start(kit):
    global _timer
    import operandi
    # kit= takes the kit's id, not the object start() gets: given the
    # object, every tick's hand-over failed without a word and automatic
    # updates never ran (Jason's first test, 2026-12-24).
    _timer = operandi.every(TICK_SECONDS, _tick, label="LightWave Bridge", kit=kit.id)


def stop():
    global _timer, _auto, _changes
    if _timer is not None:
        _timer.stop()
    if _changes is not None:
        _changes.close()
    _timer = _auto = _changes = None


def _watch(operandi):
    global _changes, _auto
    if _changes is None:
        _changes = bridge.Changes(operandi, KIT)
    if _auto is None:
        _auto = bridge.AutoUpdate(operandi, _changes)


def _tick():
    import operandi
    try:
        _watch(operandi)
        on = bool(operandi.panel_get(PANEL, "auto"))
        text = _auto.tick(on)
        if text:
            _status(operandi, text)
        for reply in messages.replies():
            _status(operandi, _answer(reply))
        _layout_stage(operandi)
    except Exception as error:  # a tick must never stop the timer
        _status(operandi, "LightWave Bridge: %s" % error)


def _answer(reply):
    text = reply.get("message") or ""
    seconds = reply.get("seconds")
    if seconds is not None and seconds >= 2:
        text += " (took %d s)" % round(seconds)
    return text


def _layout_stage(operandi):
    """While Layout works on what was sent: what it's doing and for how
    long. Printed to the Script Console once per stage."""
    global _shown
    if messages.not_running():
        text, kind = NOT_RUNNING, NOT_RUNNING
    else:
        text = messages.stage()
        kind = text.split(":")[0] if text else None
    if text:
        _status(operandi, text, log=kind != _shown)
    _shown = kind


def run(action=""):
    """lightwave_bridge.run action:send|update|reload"""
    import operandi
    _watch(operandi)
    # Asked by hand: stop waiting for anything Layout never answered (it
    # may have been restarted).
    messages.forget()
    try:
        if action == "send":
            text = bridge.send(operandi)
        elif action == "update":
            text = bridge.update(operandi, changes=_changes)
        elif action == "reload":
            text = bridge.update(operandi, force=True)
        else:
            raise bridge.BridgeError("Unknown action %r" % action)
    except (bridge.BridgeError, operandi.CommandError, OSError) as error:
        _status(operandi, str(error))
        raise
    if _auto is not None:
        _auto.sent = _auto.seen = _auto.state()
    _status(operandi, text)
