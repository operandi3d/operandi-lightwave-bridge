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
    _write(root() / "inbox", name, {"version": VERSION, "action": action,
                                    "objects": [str(o) for o in objects]})
    return name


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
