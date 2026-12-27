"""The two folders Operandi and Layout's companion share.

Operandi writes a request into inbox/ and Layout's companion
(layout/OperandiBridge.py) answers in outbox/ with the same name. A file
is written beside its final name and then renamed, so the reader never
sees half of one. Layout's copy of these rules is in that plug-in.
"""
import json
import os
import time
import uuid
from pathlib import Path

VERSION = 1
# Replies older than this are dropped unread, so the folder stays small.
KEEP_SECONDS = 3600
# A request still in the inbox after this long, with Layout busy on
# nothing else, means its companion isn't running.
WAIT_SECONDS = 5.0

# Requests this Operandi sent and Layout hasn't answered yet, by name:
# {"time": sent, "objects": [paths], "bytes": total size}.
sent = {}


def root():
    return Path(os.environ.get("OPERANDI_LIGHTWAVE_BRIDGE") or
                Path.home() / ".operandi" / "lightwave-bridge")


def _write(folder, name, data):
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / (name + ".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temp, folder / (name + ".json"))


def request(action, objects):
    """Ask Layout to "add" or "update" these object files. Returns the
    request's name; its reply has the same name."""
    if not objects:
        return None
    # Time first, so Layout takes requests in the order they were made.
    name = "%016d-%s" % (time.time_ns() // 1000, uuid.uuid4().hex[:8])
    objects = [str(o) for o in objects]
    _write(root() / "inbox", name, {"version": VERSION, "action": action,
                                    "objects": objects})
    sent[name] = {"time": time.time(), "objects": objects, "bytes": _size(objects)}
    return name


def _size(paths):
    total = 0
    for p in paths:
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def replies():
    """Layout's replies, oldest first, each read once: [{"name", "ok",
    "message"}]. A reply that can't be read is skipped and removed."""
    folder = root() / "outbox"
    out = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["name"] = path.stem
            asked = sent.pop(path.stem, None)
            if asked is not None:
                data["seconds"] = time.time() - asked["time"]
            out.append(data)
        except (OSError, ValueError):
            pass
        try:
            path.unlink()
        except OSError:
            pass
    return out


def layout_waiting():
    """Requests Layout hasn't taken yet: when they pile up, the companion
    isn't running."""
    folder = root() / "inbox"
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


def busy():
    """Whether Layout still has requests of ours to answer."""
    return bool(sent)


def stage(now=None):
    """What Layout is doing with our requests, as text for the panel, or
    None when it has nothing of ours. Layout can't say how far along a
    load is, so this says how long it has been at it."""
    if not sent:
        return None
    now = time.time() if now is None else now
    waiting = set(layout_waiting())
    taken = [n for n in sorted(sent) if n not in waiting]
    if taken:
        asked = sent[taken[0]]
        return "Layout is loading %s: %d s so far (Layout doesn't report how far along it is)" % (
            _what(asked), now - asked["time"])
    asked = sent[min(sent)]
    if now - asked["time"] > WAIT_SECONDS:
        return None  # not running; the caller says so
    return "Waiting for Layout to take %s" % _what(asked)


def not_running(now=None):
    """True when our oldest request has sat in the inbox for a while and
    Layout isn't loading anything else of ours."""
    if not sent:
        return False
    now = time.time() if now is None else now
    waiting = set(layout_waiting())
    if any(n not in waiting for n in sent):
        return False
    return now - sent[min(sent)]["time"] > WAIT_SECONDS


def forget():
    """Stop waiting for replies, e.g. after Layout was restarted."""
    sent.clear()


def _what(asked):
    objects = asked["objects"]
    name = Path(objects[0]).stem if len(objects) == 1 else "%d objects" % len(objects)
    return "%s (%s)" % (name, size_text(asked["bytes"]))


def size_text(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return ("%d %s" if unit == "bytes" else "%.1f %s") % (n, unit)
        n /= 1000.0
