"""Private per-user inbox for a single, explicitly armed Layout item.

Shared by the Python 2.7 companion and the Python 3 kit. No path or command
received from the other app is ever passed to Layout. Only a staged model
can be submitted. Both endpoints derive names from the same random ticket.
"""
from __future__ import absolute_import

from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import tempfile
import time
import uuid

VERSION = 1
TOKEN = re.compile(r"^[0-9a-f]{32}\Z")
MAX_MODEL = 128 * 1024 * 1024
MAX_MESSAGE = 8192
STALE = 6
EXPIRY = 10


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(path):
    return digest(os.path.normcase(os.path.realpath(path)).replace("\\", "/").encode("utf-8"))


def inbox():
    path = os.path.join(os.path.expanduser("~"), ".operandi-open-layout-v1")
    if not os.path.lexists(path):
        try:
            os.mkdir(path, 0o700)
        except OSError:
            if not os.path.isdir(path):
                raise
    info = os.lstat(path)
    if (not stat.S_ISDIR(info.st_mode) or os.path.islink(path)
            or os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError("Use a private local Layout inbox in your home folder")
    return path


def new_id():
    return uuid.uuid4().hex


def token(value):
    if not isinstance(value, (type(u""), str)) or not TOKEN.match(value):
        raise ValueError("Invalid Layout session identifier")
    return str(value)


def path(key, suffix):
    return os.path.join(inbox(), token(key) + "." + suffix)


def read(name, limit=MAX_MODEL):
    if os.path.islink(name) or not os.path.isfile(name):
        raise ValueError("Missing, redirected or oversized file. Use a saved revision")
    with open(name, "rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > limit:
            raise ValueError("Oversized file. Use a saved revision")
        data = stream.read(size + 1)
    if not data or len(data) != size:
        raise ValueError("Empty or oversized file. Use a saved revision")
    return data


def publish(name, data):
    """Write once. The inbox, model revisions and recovery pairs never overwrite."""
    if os.path.lexists(name):
        raise ValueError("A transfer file already exists. Check the last update")
    tmp = tempfile.NamedTemporaryFile(dir=os.path.dirname(name), prefix=".op-", delete=False)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        if os.name == "nt":
            os.rename(tmp.name, name)
        else:
            os.link(tmp.name, name)
    finally:
        if os.path.exists(tmp.name):
            os.remove(tmp.name)


def message(name, data):
    raw = json.dumps(data, sort_keys=True, allow_nan=False).encode("ascii")
    if len(raw) > MAX_MESSAGE:
        raise ValueError("Layout update record too large")
    publish(name, raw)


def load(name):
    obj = json.loads(read(name, MAX_MESSAGE).decode("ascii"))
    if not isinstance(obj, dict) or obj.get("version") != VERSION:
        raise ValueError("Layout connection version mismatch")
    return obj


def _file_id(name):
    # Older Windows Python returns zeroes here. Live updates stay Mac-only.
    info = os.stat(name)
    return "%s:%s" % (info.st_dev, info.st_ino)


def invite(key, shot, model, target, active, session):
    return dict(version=VERSION, live_check=1, key=token(key), session=token(session),
                shot=identity(shot), model=identity(model),
                target=target, active=identity(active), active_name=os.path.basename(active),
                model_sha=digest(read(model)),
                shot_sha=digest(read(shot)), shot_id=_file_id(shot), model_id=_file_id(model))


def private_invite(key, shot, model, target, label, session, generation):
    """Pin a private verified scene copy to a live scene generation."""
    card = invite(key, shot, model, target, shot, session)
    card.update(direct=1, active=token(generation), active_name=label)
    return card


def matches(shot, model, target):
    now = time.time()
    wanted = (identity(shot), identity(model), target)
    for entry in os.listdir(inbox()):
        if not entry.endswith(".listen") or not TOKEN.match(entry[:-7]):
            continue
        name = path(entry[:-7], "listen")
        try:
            if abs(now - os.lstat(name).st_mtime) > STALE:
                continue
            record = load(name)
            if (record["key"] == entry[:-7] and
                    (record["shot"], record["model"], record["target"]) == wanted):
                yield record
        except (OSError, IOError, KeyError, TypeError, ValueError):
            continue


def sibling(source, ticket, ext):
    base = re.sub(r"-op-[a-f0-9]{32}\Z", "", source[:-4])
    return base + "-op-" + token(ticket) + "." + ext


def check_deadline(request):
    stamp = request.get("sent")
    if not isinstance(stamp, (int, float)) or not -1 <= time.time() - stamp <= EXPIRY:
        raise ValueError("Request expired. Check that Layout is idle and try again")


@contextmanager
def hold_claim(ticket):
    """Serialize a claimed swap and explicit recovery, including process exit."""
    name = path(ticket, "claimed")
    if os.path.islink(name) or not os.path.isfile(name):
        raise ValueError("Cannot verify Layout's claim")
    with open(name, "r+b") as stream:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
