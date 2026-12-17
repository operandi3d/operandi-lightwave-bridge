"""Sync Checkpoint: one paired observation of a Layout session.

Layout's Operandi Sync scripts write an invitation (.lwobs) beside the
shot. Pairing answers it (.lwack). When Layout shares a checkpoint pair,
it writes a notice (.lwnote) naming it; Check for Updates compares that
pair with the Operandi side, and Apply moves only the channels the user
lists, each from the side named, as one undo step and a new revision.
Stop Sync leaves a .lwstop so Layout knows. The records carry no command
or path: only digests and the checkpoint's token.

The pairing lives in memory only: after a restart, pair a new invitation.
"""
import json
import os

from . import files, lwo3
from .lwo3 import LinkError
from . import object_link as L

WRONG = "Observation does not match this link, session or revision"
CHANGED = "The saved pair changed. Keep the original files and start a new observation"
CLOSED = "Observation closed. Use Stop Sync before pairing a new observation"
REFRESH = "Check for updates before applying a new choice"
WRONG_LINK = "Select the paired link"
RECORD_BYTES = 4096
MAX_EVENTS = 100000
INVITATION = ("version", "watch", "target", "object_key", "shot_key", "object_sha",
              "shot_sha")
PEER = ("version", "watch", "session", "link", "revision")
NOTICE = ("peer", "events", "checkpoint", "object_sha", "shot_sha")

# This Operandi run; a pairing never outlives it.
SESSION = files.unique()
_paired = None


def _hex(text, digits):
    return (isinstance(text, str) and len(text) == digits
            and all(c in "0123456789abcdef" for c in text))


def key(path):
    """The path's digest, as Layout's script writes it."""
    try:
        name = path.encode("ascii")
    except UnicodeEncodeError:
        raise LinkError("Use local ASCII paths")
    if os.name == "nt":
        name = name.replace(b"\\", b"/").lower()
    return lwo3.digest(name)


def _record(batch, path, fields):
    if not os.path.isfile(path) or os.path.islink(path) \
            or os.path.getsize(path) > RECORD_BYTES:
        raise LinkError("Invalid or unsupported observation record")
    try:
        data = json.loads(batch.read(path).decode("ascii"))
    except ValueError:
        raise LinkError("Invalid or unsupported observation record")
    if not isinstance(data, dict) or set(data) != set(fields):
        raise LinkError("Invalid or unsupported observation record")
    return data


def _sibling(path, marker, token, ext):
    if not _hex(token, 32):
        raise LinkError(WRONG)
    stem = os.path.splitext(path)[0]
    return "%s-%s-%s.%s" % (stem, marker, token, ext)


def _stem(path):
    return os.path.splitext(path)[0]


def _verify(invitation, path, link, batch):
    if not link.shot:
        raise LinkError("Attach the saved shot when importing or reconnecting the link")
    if (invitation["version"] != 1
            or _sibling(link.shot, "watch", invitation["watch"], "lwobs") != path
            or invitation["object_key"] != key(link.object)
            or invitation["shot_key"] != key(link.shot)
            or not any(t.partition(":")[0] == invitation["target"] for t in link.targets)):
        raise LinkError(WRONG)
    if (lwo3.digest(batch.read(link.object)) != invitation["object_sha"]
            or lwo3.digest(batch.read(link.shot)) != invitation["shot_sha"]):
        raise LinkError(CHANGED)


class Paired(object):
    def __init__(self, path, invitation, peer, link):
        self.path, self.invitation, self.peer = path, invitation, peer
        self.link = link.to_json()   # the link as paired
        self.notice = None
        self.review = None
        self.receipt = None
        self.closed = False

    def records(self):
        batch = files.Batch()
        if (_record(batch, self.path, INVITATION) != self.invitation
                or _record(batch, _stem(self.path) + ".lwack", PEER) != self.peer):
            raise LinkError(WRONG)
        return batch

    def connected(self, host):
        if self.closed or os.path.lexists(_stem(self.path) + ".lwstop"):
            raise LinkError(CLOSED)
        if L.selected_link(host).to_json() != self.link:
            raise LinkError(WRONG_LINK)

    def publication(self, batch):
        note = _stem(self.path) + ".lwnote"
        if not os.path.lexists(note):
            return None
        data = _record(batch, note, NOTICE)
        if (data["peer"] != self.peer
                or not isinstance(data["events"], int)
                or not 1 <= data["events"] <= MAX_EVENTS
                or not _hex(data["checkpoint"], 32)
                or not _hex(data["object_sha"], 64)
                or not _hex(data["shot_sha"], 64)):
            raise LinkError(WRONG)
        return data


# -- the actions ------------------------------------------------------------------

def pair(host, file):
    """Answer this exact invitation once."""
    global _paired
    if _paired is not None and not _paired.closed:
        raise LinkError("Use Stop Sync before pairing a new observation")
    path = files.checked(file, "lwobs")
    link = L.selected_link(host)
    batch = files.Batch()
    if lwo3.inspect(batch.read(link.object)) != link.remote:
        raise LinkError("Receive the original object's pending edits before pairing")
    invitation = _record(batch, path, INVITATION)
    _verify(invitation, path, link, batch)
    for ext in ("lwack", "lwnote", "lwstop"):
        if os.path.lexists(_stem(path) + "." + ext):
            raise LinkError("Observation already used. Start a fresh one in Layout")
    peer = dict(version=1, watch=invitation["watch"], session=SESSION, link=link.token,
                revision=link.revision)
    batch.add(_stem(path) + ".lwack", json.dumps(peer, sort_keys=True).encode("ascii"))
    batch.publish()
    _paired = Paired(path, invitation, peer, link)
    return ("Paired. In Layout: work, then End Observation, remove the Master, "
            "make a checkpoint and share it. Then Check for Updates.")


def _current():
    if _paired is None:
        raise LinkError("Pair an observation first")
    return _paired


STATUS = {"edited:operandi": "from Operandi", "edited:layout": "from Layout",
          "both": "conflict", "nonOwner:operandi": "conflict (Layout owns this channel)",
          "nonOwner:layout": "conflict (Operandi owns this channel)"}


def check(host):
    """Compare the shared checkpoint with the Operandi side. Re-reads every
    input; a notice may never change once seen."""
    p = _current()
    p.review = None
    p.connected(host)
    batch = p.records()
    notice = p.publication(batch)
    if p.notice is not None and notice != p.notice:
        raise LinkError(WRONG)
    if notice is None:
        return ("Waiting for Layout. End observation, remove the Master, make a "
                "checkpoint and share it.")
    p.notice = notice
    link = L.selected_link(host)
    object = _sibling(link.object, "checkpoint", notice["checkpoint"], "lwo")
    scene = _sibling(link.shot, "checkpoint", notice["checkpoint"], "lws")
    files.checked(object, "lwo")
    files.checked(scene, "lws")
    _verify(p.invitation, p.path, link, batch)
    adopted = L.Link.from_json(link.to_json())
    L.checkpoint(adopted, object, scene, batch)
    raw = batch.read(object)
    if (lwo3.digest(raw) != notice["object_sha"]
            or lwo3.digest(batch.read(scene)) != notice["shot_sha"]):
        raise LinkError(CHANGED)
    remote = lwo3.inspect(raw)
    data, notes = L.export(host, link)
    local, native_only = L.inspect_local(host, link, data)
    if local.get("topology") != link.local.get("topology") or \
            remote.get("topology") != link.remote.get("topology"):
        raise LinkError("Topology, point order or layer identity changed. Create a separate link")
    found = {k: link.change(k, local, remote) for k in L.CHANNELS}
    found = {k: v for k, v in found.items() if v != "clean"}
    head = "%d callbacks. " % notice["events"]
    if not found:
        return head + "No channel changes. Original pair retained."
    from . import revisions
    following = revisions.followers(host, adopted, batch, paired=True)
    p.review = dict(adopted=adopted.to_json(), local=local, remote=remote, changes=found,
                    following=[r.to_json() for r in following],
                    digests=(notice["object_sha"], notice["shot_sha"]))
    return head + "%s. Choose the channels to apply." % ", ".join(
        "%s %s" % (k, STATUS[v]) for k, v in sorted(found.items()))


def decisions(changes, send, receive, resolve):
    """channel -> side ("operandi" or "layout"). A channel goes on one side
    only; a conflict only through Resolve."""
    picked, conflicts = {}, False
    for text, side in ((send, "operandi"), (receive, "layout")):
        for name in [c.strip() for c in (text or "").split(",") if c.strip()]:
            if name not in L.CHANNELS:
                raise LinkError("Use geometry, uv, weights, morphs or materials")
            change = changes.get(name, "clean")
            if change == "clean":
                raise LinkError("%s is unchanged" % name)
            if change.startswith("edited:"):
                if change != "edited:" + side:
                    raise LinkError("Choose the side that edited %s" % name)
            elif resolve:
                conflicts = True
            else:
                raise LinkError("Resolve the %s conflict explicitly" % name)
            if name in picked:
                raise LinkError("Choose only one source for %s" % name)
            picked[name] = side
    if not picked:
        raise LinkError("List at least one changed channel under its source")
    if resolve and not conflicts:
        raise LinkError("No selected conflicts. Use Apply Selected")
    return picked


def apply(host, send, receive, resolve):
    """The listed channels, each from its side, as one new revision."""
    p = _current()
    p.connected(host)
    review = p.review
    if review is None:
        raise LinkError(REFRESH)
    picked = decisions(review["changes"], send, receive, resolve)
    p.review = None

    def apply_group():
        with host.undo_group("Apply Layout checkpoint"):
            return _apply(host, p, review, picked)

    return files.all_or_nothing(host, apply_group)


def _apply(host, p, review, picked):
    before = L.selected_link(host)
    mark = host.history()["mark"]
    from . import revisions
    link = L.Link.from_json(review["adopted"])
    batch = p.records()
    if p.publication(batch) != p.notice:
        raise LinkError(WRONG)
    _verify(p.invitation, p.path, before, batch)
    following = revisions.followers(host, link, batch, paired=True)
    if [r.to_json() for r in following] != review["following"]:
        raise LinkError(REFRESH)
    raw = batch.read(link.object)
    if (lwo3.digest(raw) != review["digests"][0]
            or lwo3.digest(batch.read(link.shot)) != review["digests"][1]):
        raise LinkError(CHANGED)
    data, notes = L.export(host, before)
    local, native_only = L.inspect_local(host, before, data)
    if local != review["local"] or lwo3.inspect(raw) != review["remote"]:
        raise LinkError(REFRESH)
    reports = []
    # Receive first: a send stages the next object, which can't be read
    # back until the whole batch is published.
    for side, action in (("layout", "receive"), ("operandi", "send")):
        chosen = sorted(k for k, s in picked.items() if s == side)
        if not chosen:
            continue
        if action == "send":
            data, notes = L.export(host, link)
            local, native_only = L.inspect_local(host, link, data)
            raw = batch.read(link.object)
        note, _, _ = L.transfer(host, link, action, chosen, batch, raw, link.object,
                                (data, notes, local, native_only))
        reports.append("%s %s.%s" % ("Sent" if action == "send" else "Received",
                                     ", ".join(chosen), note))
    L.commit(host, link, batch, following)
    p.receipt = dict(mark=mark, link=link.to_json(), before=before.to_json())
    p.closed = True
    left = sorted(set(review["changes"]) - set(picked))
    return ("%s%s Revision %d. Original files kept. Open the new shot separately. Use Stop "
            "Sync before pairing again.\nObject  %s\nShot  %s" % (
                " ".join(reports), " Other channel edits remain pending." if left else "",
                link.revision, link.object, link.shot))


def rollback(host):
    """Undo only the paired transfer, while it is still the newest step and
    nothing changed since. The published files stay."""
    p = _current()
    receipt = p.receipt
    if receipt is None:
        raise LinkError("No paired transfer to undo")
    expired = "The transfer is no longer the latest unchanged history step"
    history = host.history()
    newer = [s for s in history["undo"] if s["mark"] > receipt["mark"]]
    if (len(newer) != 1 or newer[0]["mark"] != receipt["mark"] + 1
            or L.selected_link(host).to_json() != receipt["link"]):
        raise LinkError(expired)
    host.undo()
    if L.selected_link(host).to_json() != receipt["before"]:
        raise LinkError("Could not verify restoration of the original Operandi scene")
    p.receipt = None
    return "Paired transfer undone. Published files kept. Use Stop Sync before pairing again."


def stop(host):
    """Always ends the pairing here; tells Layout when it can."""
    global _paired
    p, _paired = _paired, None
    if p is None:
        return "Not paired"
    if p.receipt is None and not os.path.lexists(_stem(p.path) + ".lwstop"):
        batch = p.records()
        batch.add(_stem(p.path) + ".lwstop", b"stopped\n")
        batch.publish()
    return "Sync stopped"


def run(host, action, file, send, receive):
    if action == "pair":
        return pair(host, file)
    if action == "check":
        return check(host)
    if action in ("apply", "resolve"):
        return apply(host, send, receive, action == "resolve")
    if action == "rollback":
        return rollback(host)
    if action == "stop":
        return stop(host)
    raise LinkError("Unknown sync action '%s'" % action)


def paired_with(records):
    """Advancing a sibling shot must not silently invalidate a live pairing."""
    return (_paired is not None and not _paired.closed
            and any(r.token == _paired.peer["link"] for r in records))


def paired_selection(host):
    if _paired is None or _paired.closed:
        return False
    ids = L.Link.from_json(_paired.link).ids
    return any(i["id"] in ids and i.get("selected") for i in host.items())
