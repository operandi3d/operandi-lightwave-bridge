"""Read linked files once and publish new sibling copies safely.

Every input is pinned by its digest when first read. Publishing writes
each new file to a hidden temporary beside it, checks that no input
changed meanwhile, then hard-links the temporary to the new name, which
fails rather than overwrite. An interruption can leave an unreferenced
copy, never a broken original.
"""
import os
import re
import secrets

from .lwo3 import LinkError, digest

# Files a link reads: objects and shots are small next to this.
MAX_BYTES = 2 * 1024 * 1024 * 1024
TOKEN = re.compile(r"^[0-9a-f]{32}$")


def unique():
    """A fresh 32-digit hex token for link ids and sibling names."""
    return secrets.token_hex(16)


def checked(path, ext):
    """path, if it is an absolute .ext path that is not a symbolic link."""
    path = str(path)
    if (not os.path.isabs(path)
            or not path.lower().endswith("." + ext)
            or any(ord(c) < 32 for c in path)
            or os.path.islink(path)):
        raise LinkError("Choose an absolute .%s file path without symbolic links" % ext)
    return path


def sibling(path, suffix, ext):
    """<stem>-op-<suffix>.<ext> beside path. An earlier -op- or
    -checkpoint- token is dropped first, so names don't keep growing."""
    folder, name = os.path.split(path)
    base = os.path.splitext(name)[0]
    while True:
        for mark in ("-checkpoint-", "-op-"):
            short, found, token = base.rpartition(mark)
            if found and TOKEN.match(token):
                base = short
                break
        else:
            break
    return os.path.join(folder, "%s-op-%s.%s" % (base, suffix, ext))


class Batch(object):
    def __init__(self):
        self.inputs = {}
        self.outputs = []

    def read(self, path):
        if not os.path.isfile(path) or os.path.islink(path):
            raise LinkError("Missing linked file %s" % path)
        if os.path.getsize(path) > MAX_BYTES:
            raise LinkError("%s is too large to link" % path)
        with open(path, "rb") as f:
            data = f.read()
        self.watch(path, digest(data))
        return data

    def watch(self, path, now):
        before = self.inputs.setdefault(path, now)
        if before != now:
            raise LinkError("Source changed during transfer")

    def add(self, path, data):
        if os.path.lexists(path):
            raise LinkError("Choose a new file. %s exists" % path)
        self.outputs.append((path, bytes(data)))

    def publish(self):
        temps = []
        try:
            for path, data in self.outputs:
                tmp = os.path.join(os.path.dirname(path), ".link-" + unique())
                with open(tmp, "xb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                temps.append(tmp)
            for path, expected in self.inputs.items():
                with open(path, "rb") as f:
                    if digest(f.read()) != expected:
                        raise LinkError("%s changed during transfer" % path)
            for (path, _), tmp in zip(self.outputs, temps):
                try:
                    os.link(tmp, path)
                except OSError as e:
                    raise LinkError("Cannot publish %s. %s. Earlier copies may remain" % (path, e))
            self.outputs = []
        finally:
            for tmp in temps:
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def all_or_nothing(host, work):
    """Runs work(); if it raises, takes back every undo step it recorded
    first, so a refusal halfway leaves the scene as it was."""
    mark = host.history()["mark"]
    try:
        return work()
    except Exception:
        made = [s for s in host.history()["undo"] if s["mark"] > mark]
        if made:
            host.undo(len(made))
        raise
