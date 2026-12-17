"""LWO Link kit: link mesh layers to an LWO3 object and move chosen
channels between Operandi and Layout (object_link.py does the work)."""
from .object_link import LinkError, run

KIT = "lwo_link"
# Which panel shows an action's result on its status line.
PANELS = {"create": "create", "import": "connect", "reconnect": "connect",
          "checkpoint": "connect", "owners": "owners", "ownOperandi": "owners",
          "ownLayout": "owners", "shareOwnership": "owners",
          "sampledRig": "sampled", "pair": "sync", "check": "sync", "stop": "sync",
          "apply": "sync", "resolve": "sync", "rollback": "sync", "shotCheck": "shot"}
# Panels whose work hasn't moved into the kit yet.
LATER = ("sampledRig", "pair", "check", "stop", "apply", "resolve", "rollback",
         "shotCheck")


def start(kit):
    pass


def stop():
    pass


def link(action="", file="", shot="", channels="geometry", replace="false"):
    """lwo_link.link action:<action> [file:] [shot:] [channels:] [replace:]"""
    import operandi  # inside Operandi only; the other modules test without it
    panel = "%s.%s" % (KIT, PANELS.get(action, "transfer"))
    if action in LATER:
        message = "This part of LWO Link isn't in this kit version yet"
        operandi.panel_set(panel, "status", message)
        raise LinkError(message)
    try:
        message = run(operandi, action, file or "", shot or "", channels or "",
                      str(replace).lower() in ("true", "1", "yes"))
    except (LinkError, operandi.CommandError) as e:
        operandi.panel_set(panel, "status", str(e))
        raise
    operandi.panel_set(panel, "status", message)
    print(message)
