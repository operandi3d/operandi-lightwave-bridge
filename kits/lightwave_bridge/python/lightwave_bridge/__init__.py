"""LightWave Bridge kit: send meshes to Layout and keep them up to date
(bridge.py does the work, messages.py carries it to Layout)."""
import time

from . import bridge, messages

KIT = "lightwave_bridge"
PANEL = KIT + ".bridge"
TICK_SECONDS = 1.0
# A request Layout hasn't taken after this long means its companion isn't
# running.
WAIT_SECONDS = 5.0
NOT_RUNNING = ("Layout hasn't picked this up. In Layout, run Generic_OperandiBridge "
               "in Utilities > Command Input.")

_auto = None
_timer = None


def _status(host, text):
    host.panel_set(PANEL, "status", text)
    print(text)


def start(kit):
    global _timer
    import operandi
    # kit= takes the kit's id, not the object start() gets: given the
    # object, every tick's hand-over failed without a word and automatic
    # updates never ran (Jason's first test, 2026-12-24).
    _timer = operandi.every(TICK_SECONDS, _tick, label="LightWave Bridge", kit=kit.id)


def stop():
    global _timer, _auto
    if _timer is not None:
        _timer.stop()
    _timer = _auto = None


def _tick():
    global _auto
    import operandi
    if _auto is None:
        _auto = bridge.AutoUpdate(operandi)
    try:
        on = bool(operandi.panel_get(PANEL, "auto"))
        text = _auto.tick(on)
        if text:
            _status(operandi, text)
        for reply in messages.replies():
            _status(operandi, reply.get("message") or "")
        waiting = messages.layout_waiting()
        if waiting and time.time() - int(waiting[0][:16]) / 1e6 > WAIT_SECONDS:
            _status(operandi, NOT_RUNNING)
    except Exception as error:  # a tick must never stop the timer
        _status(operandi, "LightWave Bridge: %s" % error)


def run(action=""):
    """lightwave_bridge.run action:send|update|reload"""
    import operandi
    try:
        if action == "send":
            text = bridge.send(operandi)
        elif action == "update":
            text = bridge.update(operandi)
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
