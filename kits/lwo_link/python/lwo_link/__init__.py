"""LWO Link kit: link mesh layers to an LWO3 object and move chosen
channels between Operandi and Layout (object_link.py does the work)."""
from .object_link import LinkError, run
from . import direct_send, layout_setup, new_scene, open_layout, review, sampled, sync

KIT = "lwo_link"
# Which panel shows an action's result on its status line.
PANELS = {"create": "create", "import": "connect", "reconnect": "connect",
          "checkpoint": "connect", "owners": "owners", "ownOperandi": "owners",
          "ownLayout": "owners", "shareOwnership": "owners",
          "sampledRig": "sampled", "pair": "sync", "check": "sync", "stop": "sync",
          "apply": "sync", "resolve": "sync", "rollback": "sync", "shotCheck": "shot",
          "shotApply": "shot", "shotResolve": "shot", "shotOwnOperandi": "shot",
          "shotOwnLayout": "shot", "shotShare": "shot"}
PANELS.update({action: "newScene" for action in new_scene.ACTIONS})
# Panels whose work hasn't moved into the kit yet.
LATER = ()
SYNC = ("pair", "check", "stop", "apply", "resolve", "rollback")


def start(kit):
    pass


def stop():
    new_scene.cancel()
    open_layout.cancel()
    direct_send.cancel()


def show():
    """UIC-03, UIC-116. Send a fresh prop or show its linked destination."""
    import operandi
    operandi.run("layout.window hash:kit.lwo_link.live open:true")
    try:
        if not any(item.get("selected") for item in operandi.items()):
            raise LinkError("Select exactly one polygon mesh to send to Layout")
        if direct_send.selected_is_new(operandi):
            operandi.panel_set(open_layout.LIVE, "status", "Checking the Layout destination. Wait for confirmation.")
            message = direct_send.run(operandi, "directSend", launch=layout_setup.launch)
        else:
            message = open_layout.preview(operandi)
    except (LinkError, operandi.CommandError, OSError) as error:
        # No connection yet is a normal first visit to the palette.
        message = str(error)
    operandi.panel_set(open_layout.LIVE, "status", message)


def copySetup():
    """Explicit clipboard action. Layout owns the decision to load the plug-in."""
    import operandi
    try:
        message = layout_setup.copy_setup()
    except LinkError as error:
        operandi.panel_set(open_layout.LIVE, "status", str(error))
        raise
    operandi.panel_set(open_layout.LIVE, "status", message)


def link(action="", file="", shot="", channels="geometry", replace="false", send="",
         receive="", mode="0", window=""):
    """lwo_link.link action:<action> [file:] [shot:] [channels:] [replace:]
    [send:] [receive:] [mode:] [window:]"""
    import operandi  # inside Operandi only; the other modules test without it
    panel = "%s.%s" % (KIT, PANELS.get(action, "transfer"))
    if action in open_layout.ACTIONS and window not in ("", None):
        panel = KIT + ".live"
    if action in ("directSend", "directConfirm", "directCancel", "directPair", "directAbandon"):
        panel = KIT + ".live"
    if action in LATER:
        message = "This part of LWO Link isn't in this kit version yet"
        operandi.panel_set(panel, "status", message)
        raise LinkError(message)
    try:
        if action == "directPair":
            message = direct_send.preview(operandi)
        elif action in ("directSend", "directConfirm", "directCancel", "directAbandon"):
            operandi.panel_set(panel, "status", "Checking the Layout destination. Wait for confirmation.")
            message = direct_send.run(operandi, action, window=window, launch=layout_setup.launch)
        elif action in open_layout.ACTIONS:
            # UIC-116. A previous success must not look like this send's receipt.
            if action in ("openSend", "openRevert", "openConfirm"):
                operandi.panel_set(panel, "status", "Checking the open Layout shot. "
                                   "Wait for confirmation before saving or making more edits.")
            message = open_layout.run(operandi, action, window)
        elif action in new_scene.ACTIONS:
            message = new_scene.run(operandi, action, shot or "", mode)
        elif action == "sampledRig":
            message = sampled.run(operandi, shot or "", file or "")
        elif action.startswith("shot"):
            message = review.run(operandi, action, shot or "", send or "", receive or "",
                                 channels or "")
        elif action in SYNC:
            message = sync.run(operandi, action, file or "", send or "", receive or "")
        else:
            message = run(operandi, action, file or "", shot or "", channels or "",
                          str(replace).lower() in ("true", "1", "yes"))
    except (LinkError, operandi.CommandError, OSError) as e:
        operandi.panel_set(panel, "status", str(e))
        raise
    operandi.panel_set(panel, "status", message)
    print(message)
