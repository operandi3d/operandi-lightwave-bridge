"""Review Shot Changes: one original item at a time, compared with a saved
Layout shot. Operandi owns the native document, Layout owns the chosen
shot. A check reads both sides and remembers the result once; applying
a choice uses it up, even on failure, and never writes the reviewed shot.

Each item's motion splits into three shot channels:
- transforms: an object's unkeyed position, rotation and scale, and its
  pivot;
- rig: a joint's unkeyed pose and setup values, and other unkeyed
  channels such as a morph's setup amount;
- animation: every keyed channel.
A channel's baselines (the native values and the shot's values when both
last agreed) live in the item's LWS.SHOT.v1 tag, with its owner policy.
"""
import hashlib
import json
import os

from . import files
from .lwo3 import LinkError

TAG = "LWS.SHOT.v1"
ITEM_TAG = "LWS.ITEM.v1"
NAMES = ("transforms", "rig", "animation")
TRANSFORM = ("pos.X", "pos.Y", "pos.Z", "rot.X", "rot.Y", "rot.Z", "scl.X", "scl.Y", "scl.Z")
FIELDS = (("translation", 0), ("rotation", 3), ("scale", 6))
PANEL = "lwo_link.shot"
EXPIRED = "The shot review expired. Check the selected original and its shot again"
SELECT = "Select one original item from an opened LWSC 8 scene"
STALE = "The source shot, object files or item identities changed. Open a fresh checkpoint"
NO_TRACKS = "This item has no supported motion records"
INVALID = "Incomplete shot channel history. Reopen the original LWSC 8 scene"
TRACKS = ("Adding or removing a keyed track requires a separate scene copy. "
          "Reopen that shot to review its keys")
POLICIES = ("shared", "operandi", "layout")

_review = None


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def owner(tags):
    try:
        o = json.loads((tags or {})[ITEM_TAG])
    except (KeyError, ValueError, TypeError):
        return None
    if not isinstance(o, dict) or set(o) != {"native", "layout", "up", "revision"}:
        return None
    return o


def keyed(channel):
    """A curve beyond one setup key at time zero."""
    keys = channel["curve"]["keys"]
    return len(keys) > 1 or bool(keys) and keys[0]["time"] != 0


def split(data):
    """The item's values per shot channel, and which tracks are keyed."""
    groups = {n: {} for n in NAMES}
    joint = data["joint"]
    keyed_names = []
    for name, ch in sorted(data["channels"].items()):
        if keyed(ch):
            groups["animation"][name] = ch["curve"]
            groups[NAMES[_home(data, name)]].setdefault("@rest", {})[name] = ch["rest"]
            keyed_names.append(name)
        else:
            groups[NAMES[_home(data, name)]][name] = ch
    # Unanimated components live in the transform itself; animated ones
    # there are only the pose at the current frame.
    t = data["transform"]
    for field, first in FIELDS:
        for i in range(3):
            name = TRANSFORM[first + i]
            if name not in data["channels"]:
                groups["rig" if joint else "transforms"][name] = t[field][i]
    groups["transforms"]["@pivot"] = data["pivot"]
    tracks = {"joint": joint, "keyed": keyed_names}
    return groups, tracks


def digests(data):
    groups, tracks = split(data)
    return [_digest(groups[n]) for n in NAMES], tracks


def supports(tracks, data, index):
    if index == 0:
        return not tracks["joint"]
    if index == 1:
        return tracks["joint"] or any(n not in TRANSFORM for n in data["channels"])
    return bool(tracks["keyed"])


def change(base, local, remote, policy):
    """clean, edited:<side>, both, or nonOwner:<side>."""
    here, there = base["local"] != local, base["remote"] != remote
    if not here and not there:
        return "clean"
    if here and there:
        return "both"
    side = "operandi" if here else "layout"
    return ("nonOwner:" if policy != "shared" and policy != side else "edited:") + side


def read_state(tags, origin):
    raw = (tags or {}).get(TAG)
    if not raw:
        return None
    try:
        state = json.loads(raw)
        if state["origin"] != origin or len(state["channels"]) != 3:
            raise ValueError
        for c in state["channels"]:
            if set(c) != {"revision", "policy", "local", "remote"} \
                    or c["policy"] not in POLICIES or c["revision"] < 1:
                raise ValueError
    except (ValueError, KeyError, TypeError):
        raise LinkError(INVALID)
    return state


def _selected(host):
    chosen = [i for i in host.items() if i.get("selected")]
    if len(chosen) != 1:
        raise LinkError(SELECT)
    item = chosen[0]
    origin = owner(item.get("tags"))
    if origin is None or origin["native"] != item["id"]:
        raise LinkError("The selected item has no original LightWave identity")
    return item, origin


def _match(host, item, origin, path):
    """The shot's item for this original, after checking that every
    original item of the same import is still the same item there."""
    found = host.file_items(path)["items"]
    by_layout = {}
    for f in found:
        o = owner(f.get("tags"))
        if o is not None:
            by_layout[o["layout"]] = (f, o)
    mine = {}
    for i in host.items():
        o = owner(i.get("tags"))
        if o is not None and o["revision"] == origin["revision"]:
            mine[o["layout"]] = (i, o)
    if set(mine) != set(by_layout):
        raise LinkError(STALE)
    local_ids = {i["id"]: o["layout"] for i, o in mine.values()}
    file_ids = {f["id"]: o["layout"] for f, o in by_layout.values()}
    for layout, (i, o) in mine.items():
        f, fo = by_layout[layout]
        if (o["up"] != fo["up"] or i["kind"] != f["kind"]
                or local_ids.get(i["parent"]) != file_ids.get(f["parent"])):
            raise LinkError(STALE)
    return by_layout[origin["layout"]]


class Review(object):
    def __init__(self, path, item, origin, mark, digest, base, local, remote, data):
        self.path, self.item, self.origin = path, item, origin
        self.mark, self.digest = mark, digest
        self.base, self.local, self.remote, self.data = base, local, remote, data
        self.changes = [change(base["channels"][i], local[i], remote[i],
                               base["channels"][i]["policy"]) for i in range(3)]


def check(host, path):
    global _review
    _review = None
    path = files.checked(path, "lws")
    item, origin = _selected(host)
    batch = files.Batch()
    digest = files.digest(batch.read(path))
    here = host.anim_get(item["id"])
    there, there_origin = _match(host, item, origin, path)
    if here["time"]["rate"] != there["time"]["rate"]:
        raise LinkError("The frame rate changed. Open a fresh shot")
    local, tracks = digests(here)
    remote, remote_tracks = digests(there)
    if tracks != remote_tracks:
        raise LinkError(TRACKS)
    if not any(supports(tracks, here, i) for i in range(3)):
        raise LinkError(NO_TRACKS)
    base = read_state(item.get("tags"), origin)
    if base is None:
        # Without history, only the very shot the item was opened from can
        # supply the baselines.
        if there_origin["revision"] != origin["revision"]:
            raise LinkError("First check the unchanged original shot and assign a channel "
                            "owner to record its baselines")
        base = {"origin": origin, "tracks": tracks,
                "channels": [dict(revision=1, policy="shared", local=remote[i],
                                  remote=remote[i]) for i in range(3)]}
    elif base["tracks"] != tracks:
        raise LinkError(TRACKS)
    batch.publish()
    _review = Review(path, item, origin, host.history()["mark"], digest, base, local,
                     remote, here)
    return summary(_review)


STATUS = {"clean": "up to date", "edited:operandi": "Operandi edited",
          "edited:layout": "Layout edited", "both": "conflict, both edited",
          "nonOwner:operandi": "conflict, Operandi edited outside ownership",
          "nonOwner:layout": "conflict, Layout edited outside ownership"}


def summary(r):
    lines = ["%s (%08X) — %s" % (r.item["name"], r.origin["layout"], r.path)]
    for i, name in enumerate(NAMES):
        c = r.base["channels"][i]
        owner_name = {"shared": "Shared", "operandi": "Operandi", "layout": "Layout"}[c["policy"]]
        if r.changes[i] == "clean" and not supports(r.base["tracks"], r.data, i):
            status = "no supported controls"
        else:
            status = STATUS[r.changes[i]]
        lines.append("%s — %s, revision %d — %s" % (name, owner_name, c["revision"], status))
    return "\n".join(lines)


def names(text):
    out = []
    for word in [w.strip() for w in (text or "").split(",") if w.strip()]:
        if word not in NAMES:
            raise LinkError("Use transforms, rig or animation")
        if NAMES.index(word) in out:
            raise LinkError("Repeated shot channel %s" % word)
        out.append(NAMES.index(word))
    return out


def choices(r, send, receive, resolve):
    sources, conflict = {}, False
    for text, side in ((send, "operandi"), (receive, "layout")):
        for i in names(text):
            name = NAMES[i]
            if i in sources:
                raise LinkError("Choose only one source for %s" % name)
            sources[i] = side
            c = r.changes[i]
            if c == "clean":
                raise LinkError("%s is unchanged" % name)
            if c.startswith("edited:"):
                if c != "edited:" + side:
                    raise LinkError("Choose %s for %s" % (c[7:].capitalize(), name))
            elif not resolve:
                raise LinkError("Choose which %s edit to keep and use Resolve Conflicts "
                                "and Apply" % name)
            else:
                conflict = True
    if not sources:
        raise LinkError("List the changed shot channels under their sources")
    if resolve and not conflict:
        raise LinkError("Use Apply Selected for changes without a conflict")
    return sources


def _take(host, path):
    """The remembered review, if nothing has moved since it was made."""
    global _review
    r, _review = _review, None
    if r is None:
        raise LinkError("Check Shot Changes in this scene first")
    item, origin = _selected(host)
    if (files.checked(path, "lws") != r.path or item["id"] != r.item["id"]
            or host.history()["mark"] != r.mark):
        raise LinkError(EXPIRED)
    return r


def _save(host, r, base):
    host.set_tag(r.item["id"], TAG, json.dumps(base, sort_keys=True))


def assign(host, path, channels, policy):
    r = _take(host, path)
    chosen = names(channels)
    if not chosen:
        raise LinkError("List the shot channels to assign")
    batch = files.Batch()
    if files.digest(batch.read(r.path)) != r.digest:
        raise LinkError(EXPIRED)
    base = json.loads(json.dumps(r.base))
    changed = []
    for i in chosen:
        if not supports(base["tracks"], r.data, i):
            raise LinkError("This item has no supported %s controls" % NAMES[i])
        c = base["channels"][i]
        if c["policy"] != policy:
            c["policy"] = policy
            c["revision"] += 1
            changed.append(NAMES[i])
    had = read_state(r.item.get("tags"), r.origin) is not None
    if not changed and had:
        return "Shot owners unchanged"
    batch.publish()
    with host.undo_group("Shot Channel Owners"):
        _save(host, r, base)
    if not changed:
        return "Recorded shot channel history. Check again before transferring"
    who = {"shared": "Either app", "operandi": "Operandi", "layout": "Layout"}[policy]
    return "%s owns %s. Check again before transferring" % (who, ", ".join(changed))


def _home(data, name):
    """The shot channel an unkeyed value belongs to."""
    return 1 if data["joint"] or name not in TRANSFORM else 0


def receive_values(r, there, chosen):
    """anim_set arguments that take the shot's values for the chosen
    shot channels and keep the native values for the rest."""
    here = r.data
    channels, transform, pivot = {}, None, None
    for name, ch in there["channels"].items():
        mine = here["channels"][name]
        if keyed(ch):
            curve = ch["curve"] if 2 in chosen else mine["curve"]
            rest = ch["rest"] if _home(there, name) in chosen else mine["rest"]
        elif _home(there, name) in chosen:
            curve, rest = ch["curve"], ch["rest"]
        else:
            continue
        if {"curve": curve, "rest": rest} != mine:
            channels[name] = {"curve": curve, "rest": rest}
    for field, first in FIELDS:
        for i in range(3):
            name = TRANSFORM[first + i]
            if name in there["channels"] or _home(there, name) not in chosen:
                continue
            value = there["transform"][field][i]
            if value != here["transform"][field][i]:
                transform = transform or json.loads(json.dumps(here["transform"]))
                transform[field][i] = value
    if 0 in chosen and there["pivot"] != here["pivot"]:
        pivot = there["pivot"]
    return channels, transform, pivot


def apply(host, path, send, receive, resolve, write=None):
    r = _take(host, path)
    picked = choices(r, send, receive, resolve)
    batch = files.Batch()
    if files.digest(batch.read(r.path)) != r.digest:
        raise LinkError(EXPIRED)
    there, _ = _match(host, r.item, r.origin, r.path)
    incoming = [i for i, s in picked.items() if s == "layout"]
    outgoing = [i for i, s in picked.items() if s == "operandi"]
    base = json.loads(json.dumps(r.base))
    messages = []
    remote_after = list(r.remote)
    if outgoing:
        if write is None:
            raise LinkError("Sending shot channels to Layout needs a newer Operandi")
        target, after = write(host, r, there, outgoing, batch)
        remote_after = after
        for i in range(3):
            if i not in outgoing and after[i] != r.remote[i]:
                raise LinkError("This transfer would affect an unselected shot channel")
        messages.append("Sent %s to %s. Choose that shot next." % (send.strip(), target)
                        if target else "Matching shot values acknowledged. No copy needed.")

    def work():
        with host.undo_group("Review Shot Changes"):
            if incoming:
                channels, transform, pivot = receive_values(r, there, incoming)
                host.anim_set(r.item["id"], channels or None, transform=transform, pivot=pivot)
            local_after, tracks = digests(host.anim_get(r.item["id"]))
            if tracks != base["tracks"]:
                raise LinkError(TRACKS)
            for i in range(3):
                expected = r.remote[i] if i in incoming else r.local[i]
                if local_after[i] != expected:
                    raise LinkError("This transfer would affect an unselected shot channel")
                if i in picked:
                    c = base["channels"][i]
                    c["local"], c["remote"] = local_after[i], remote_after[i]
                    c["revision"] += 1
            _save(host, r, base)
            batch.publish()

    files.all_or_nothing(host, work)
    if incoming:
        messages.insert(0, "Received %s." % receive.strip())
    return " ".join(messages)


def run(host, action, path, send, receive, channels):
    for field in ("send", "receive", "channels"):
        try:
            host.panel_set(PANEL, field, "")
        except Exception:
            pass
    if action == "shotCheck":
        return check(host, path)
    if action in ("shotApply", "shotResolve"):
        return apply(host, path, send, receive, action == "shotResolve")
    policy = {"shotOwnOperandi": "operandi", "shotOwnLayout": "layout",
              "shotShare": "shared"}[action]
    return assign(host, path, channels, policy)
