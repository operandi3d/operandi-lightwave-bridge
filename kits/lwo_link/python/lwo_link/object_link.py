"""The LWO Link: mesh layers in Operandi tied to an LWO3 object on disk.

The link record lives in an item tag on every linked mesh, so it saves
with the scene and follows undo. It holds two baselines, one per side,
because an Operandi export and a Layout save need not encode the same
channel the same way. A send writes a new revision beside the object;
nothing replaces a live object or shot.

Everything here goes through `host`, the operandi module (or a stand-in
in tests): the kit reads meshes and files and writes meshes and tags.
"""
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile

from . import files, layers, lwo3, materials, shading, shot
from .lwo3 import LinkError

TAG = "LWO.LINK.v2"
CHANNELS = lwo3.CHANNELS
OWNERS = ("shared", "operandi", "layout")
MISSING = "Select an original linked mesh"
INVALID = "Incomplete or mismatched LWO link. Restore the original items or detach"
# Channels whose transfer this kit can do so far.
READY = CHANNELS


def channel_list(text):
    names = sorted({c.strip() for c in (text or "").split(",") if c.strip()})
    if not names or any(c not in CHANNELS for c in names):
        raise LinkError("Choose channels from %s" % ", ".join(CHANNELS))
    return names


# -- the record ---------------------------------------------------------------

class Link(object):
    FIELDS = ("token", "ids", "pivots", "object", "shot", "targets",
              "local", "remote", "native_materials", "revision", "channel_state")

    def __init__(self, **fields):
        self.token = files.unique()
        self.ids, self.pivots, self.targets = [], [], []
        self.object, self.shot = "", None
        self.local, self.remote = {}, {}
        self.native_materials = ""
        self.revision = 1
        self.channel_state = {}
        for key, value in fields.items():
            setattr(self, key, value)

    def to_json(self):
        data = {k: getattr(self, k) for k in self.FIELDS}
        if not self.channel_state:
            del data["channel_state"]
        return json.dumps(data, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, text):
        try:
            data = json.loads(text)
        except ValueError:
            raise LinkError(INVALID)
        if not isinstance(data, dict) or set(data) - set(cls.FIELDS) \
                or set(cls.FIELDS) - set(data) - {"channel_state"}:
            raise LinkError(INVALID)
        link = cls(**data)
        if not link.valid():
            raise LinkError(INVALID)
        return link

    def valid(self):
        state = self.channel_state
        return (isinstance(self.revision, int) and self.revision > 0
                and len(set(self.ids)) == len(self.ids) == len(self.pivots) > 0
                and files.TOKEN.match(self.token or "") is not None
                and all(len(bytes.fromhex(p)) == 12 for p in self.pivots)
                and (not state or (set(state) == set(CHANNELS) and all(
                    s.get("owner") in OWNERS and 1 <= s.get("revision", 0) <= self.revision
                    for s in state.values()))))

    # -- channel state (owners) --------------------------------------------

    def state(self, key):
        return self.channel_state.get(key) or {"owner": "shared", "revision": self.revision}

    def owner(self, key):
        owner = self.state(key)["owner"]
        return None if owner == "shared" else owner

    def change(self, key, local, remote):
        """clean, edited:<side>, both, or nonOwner:<side>."""
        here = self.local.get(key) != local.get(key)
        there = self.remote.get(key) != remote.get(key)
        if not here and not there:
            return "clean"
        if here and there:
            return "both"
        side = "operandi" if here else "layout"
        owner = self.owner(key)
        return ("nonOwner:" if owner and owner != side else "edited:") + side

    def advance(self, changed):
        """A checkpoint moves the link without approving a channel; a
        transfer or an owner change advances only the changed channels."""
        if not self.channel_state:
            self.channel_state = {k: dict(self.state(k)) for k in CHANNELS}
        for key in changed:
            self.channel_state[key]["revision"] += 1
        self.revision += 1

    def summary(self, local, remote):
        words = {"both": "conflict",
                 "nonOwner:operandi": "conflict, Layout owns this channel",
                 "nonOwner:layout": "conflict, Operandi owns this channel",
                 "edited:operandi": "Operandi", "edited:layout": "Layout"}
        detail = ["%s (%s)" % (k, words[self.change(k, local, remote)])
                  for k in CHANNELS if self.change(k, local, remote) != "clean"]
        return ", ".join(detail) or "up to date"

    def status(self, local, remote):
        where = self.object + (" + " + self.shot if self.shot else "")
        return "Revision %d. %s — %s. Transforms, rig and animation stay in the shot." % (
            self.revision, where, self.summary(local, remote))

    def owner_summary(self):
        lines = ["Revision %d. %s" % (self.revision, self.object)]
        for key in CHANNELS:
            s = self.state(key)
            lines.append("%s — %s, revision %d" % (key, s["owner"].capitalize()
                                                    if s["owner"] != "operandi" else "Operandi",
                                                    s["revision"]))
        return "\n".join(lines)


# -- reading and saving the record --------------------------------------------

def _selected(host):
    return [i for i in host.items() if i.get("selected")]


def selected_link(host, *, missing=MISSING):
    picked = _selected(host)
    if not picked:
        raise LinkError(missing)
    value = (picked[0].get("tags") or {}).get(TAG)
    if not value:
        raise LinkError(missing)
    link = Link.from_json(value)
    members = set(link.ids)
    tagged = {i["id"]: (i.get("tags") or {}).get(TAG) for i in host.items()}
    if (not all(i["id"] in members for i in picked)
            or any(tagged.get(id) != value for id in link.ids)):
        raise LinkError(INVALID)
    return link


def save(host, link):
    value = link.to_json()
    for id in link.ids:
        host.set_tag(id, TAG, value)


def commit(host, link, batch, following=()):
    from . import revisions
    for other in following:
        other.shot = link.shot
    revisions.publish(host, batch, [link, *following])


def detach(host):
    """A duplicate inherits the tag but not the id: detach it alone. If a
    layer was deleted, the surviving originals unlink together."""
    picked = _selected(host)
    value = picked and (picked[0].get("tags") or {}).get(TAG)
    if not value:
        raise LinkError(MISSING)
    link = Link.from_json(value)
    owner = picked[0]["id"] in link.ids
    if any((i["id"] in link.ids) != owner or (i.get("tags") or {}).get(TAG) != value
           for i in picked):
        raise LinkError(INVALID)
    targets = link.ids if owner else [i["id"] for i in picked]
    present = {i["id"]: (i.get("tags") or {}).get(TAG) for i in host.items()}
    for id in targets:
        if present.get(id) == value:
            host.set_tag(id, TAG, "")
    return "Detached. Files kept"



def private_direct(record):
    """Recognize the private direct workspace without opening the inbox."""
    return any(parent.name == record.token and parent.parent.name == "direct-v1"
               for parent in (Path(record.object).parent, Path(record.shot or "").parent))

# -- the Operandi side as an LWO3 object ---------------------------------------

def export(host, link):
    """The linked meshes as one LWO3 object, a layer per mesh in link
    order, each at its original pivot."""
    kinds = {i["id"]: i.get("kind") for i in host.items()}
    for id in link.ids:
        if kinds.get(id) != "mesh":
            raise LinkError("Linked mesh %s is missing or not a mesh" % id)
    layers.verify_sources(host, link.ids)
    folder = tempfile.mkdtemp(prefix="lwo-link-")
    try:
        path = os.path.join(folder, "link.lwo")
        notes = host.export_file(path, format="lwo3", items=link.ids, local=True) or []
        layers.verify_base(host, link.ids, path)
        with open(path, "rb") as f:
            data = f.read()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    pivots = [bytes.fromhex(p) for p in link.pivots]
    placed = layers.place(data, pivots)
    if private_direct(link) and any(any(struct.unpack(">3f", pivot)) for pivot in pivots):
        layers.verify_translation(data, placed)
    data = placed
    expected = sum(len(host.mesh_get(id)["polygons"]) for id in link.ids)
    if layers.polygon_count(data) != expected:
        raise LinkError("Exported face count differs from the base mesh. Check the Mesh Stack and unsupported polygons")
    return data, notes


def check_images(host, path, merged):
    """The sent file must read back, and each surface may only use images
    the receiving file already has: a new image needs a clip Layout can't
    get from a link."""
    folder = tempfile.mkdtemp(prefix="lwo-link-")
    try:
        sent = os.path.join(folder, "sent.lwo")
        with open(sent, "wb") as f:
            f.write(merged)
        after = host.file_materials(sent)["materials"]
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    before = host.file_materials(path)["materials"]
    for name, m in after.items():
        known = set((before.get(name) or {}).get("images", {}).values())
        if not set(m.get("images", {}).values()) <= known:
            raise LinkError("Linked image paths or colour settings changed")


def inspect_local(host, link, data):
    """The Operandi side's fingerprints. A material edit with no LWO3 form
    still blocks an incoming material update: it shows as a local change."""
    local = dict(data.hashes) if isinstance(data, lwo3.Object) else lwo3.inspect(data)
    native = materials.fingerprint(host, materials.used_tags(host, link.ids))
    native_only = (link.native_materials != native
                   and local.get("materials") == link.local.get("materials"))
    if native_only:
        local["materials"] = "native-" + native
    return local, native_only


# -- receiving into the linked meshes ------------------------------------------

def _keep_names(name, before, after):
    if set(before) - set(after):
        raise LinkError("Receiving would remove a named %s" % name)


def receive(host, link, path, channels):
    """The chosen channels of `path` written into the linked meshes, as
    part of the command's one undo step. Point order and polygons must
    match exactly."""
    found = host.file_meshes(path)
    incoming = found["meshes"]
    if "weights" in channels:
        for note in found.get("notes", []):
            if "per-polygon values of weight map" in note:
                raise LinkError("Cannot safely receive. %s" % note)
    if len(incoming) != len(link.ids):
        raise LinkError("Linked layer count changed")
    updates = []
    for id, src in zip(link.ids, incoming):
        dst = host.mesh_get(id, data=True)
        if len(dst["points"]) != len(src["points"]) or \
                [list(p) for p in dst["polygons"]] != [list(p) for p in src["polygons"]]:
            raise LinkError("Linked mesh topology or point order changed")
        update = {}
        if "uv" in channels:
            _keep_names("UV map", dst.get("uvs", {}), src.get("uvs", {}))
            update["uvs"] = src.get("uvs", {})
        if "weights" in channels:
            _keep_names("weight map", dst.get("weights", {}), src.get("weights", {}))
            update["weights"] = src.get("weights", {})
        if "morphs" in channels:
            _keep_names("morph target", dst.get("morphs", {}), src.get("morphs", {}))
            update["morphs"] = src.get("morphs", {})
        updates.append((id, src["points"] if "geometry" in channels else dst["points"], update))
    plans = materials.plan(host, link.ids, incoming, path) if "materials" in channels else []
    for id, points, update in updates:
        host.mesh_set(points, item=id, **update)
    materials.apply(host, plans)


# -- the actions ---------------------------------------------------------------

def _not_yet(channels):
    later = [c for c in channels if c not in READY]
    if later:
        raise LinkError("This kit version can't transfer %s yet. Transfer the "
                        "other channels" % ", ".join(later))


def start(host, action, file, shot_path, batch):
    create = action == "create"
    object = files.checked(file, "lwo")
    if create and shot_path:
        raise LinkError("Load the new object into a shot before attaching the shot")
    if create:
        ids = [i["id"] for i in _selected(host)]
        pivots = None
        raw = None
    else:
        raw = batch.read(object)
        pivots = [p.hex() for p in layers.pivots(raw)]
        ids = _import_layers(host, object, len(pivots))
    if not ids:
        raise LinkError("Select the meshes to link")
    tagged = [i for i in host.items() if i["id"] in ids and TAG in (i.get("tags") or {})]
    if tagged:
        raise LinkError("Already linked. Detach first")
    link = Link(ids=ids, object=object, pivots=pivots or [bytes(12).hex()] * len(ids))
    data, notes = export(host, link)
    notes = list(notes) + shading.crease_notes(host, ids)
    link.native_materials = materials.fingerprint(host, materials.used_tags(host, ids))
    link.local = lwo3.inspect(data)
    if raw is None:
        batch.add(object, data)
        link.remote = dict(link.local)
    else:
        lwo3.merge(raw, data, ["geometry"])
        link.remote = lwo3.inspect(raw)
    if shot_path:
        attach(link, shot_path, batch)
    commit(host, link, batch)
    return "Linked %d layers at %s. %s" % (
        len(ids), object, ". ".join(notes) if create else "Select a linked mesh to update")


def _import_layers(host, path, count):
    """Adds the object's layers; one polygon mesh per layer, in order."""
    meshes = host.file_meshes(path)["meshes"]
    if len(meshes) != count or any(not m["polygons"] for m in meshes):
        raise LinkError("Link requires one polygon mesh per layer")
    taken = set()
    for item in host.items():
        if item.get("kind") == "mesh":
            taken.update(m for m in host.mesh_get(item["id"], data=True).get("materials", []) if m)
    clash = sorted(taken & {m for mesh in meshes for m in mesh.get("materials", []) if m})
    if clash:
        raise LinkError("Material '%s' already exists. Link into a separate scene" % clash[0])
    new = set(host.import_file(path))
    ids = [i["id"] for i in host.items() if i["id"] in new and i.get("kind") == "mesh"]
    if len(ids) != count:
        raise LinkError("Link requires one polygon mesh per layer")
    return ids


def attach(link, path, batch, data=None):
    path = files.checked(path, "lws")
    if data is None:
        data = batch.read(path)
    found = shot.targets(data, link.object, os.path.dirname(path))
    if link.targets and link.targets != found:
        raise LinkError("Layout item IDs, instances or layer references changed")
    for key in found:
        n = key.partition(":")[2]
        if not n.isdigit() or not 0 < int(n) <= len(link.ids):
            raise LinkError("Shot references a missing object layer")
    link.shot, link.targets = path, found


def stage(link, data, batch):
    suffix = files.unique()
    object = files.sibling(link.object, suffix, "lwo")
    batch.add(object, data)
    if link.shot:
        folder = os.path.dirname(link.shot)
        copy = shot.stage(batch.read(link.shot), link.object, object, folder)
        new_shot = files.sibling(link.shot, suffix, "lws")
        batch.add(new_shot, copy)
        link.shot = new_shot
    link.object = object


def checkpoint(link, file, shot_path, batch):
    """Adopt a checkpoint pair made from the current linked files without
    approving any of its changes; a later Receive picks which to take."""
    invalid = "Choose a matching checkpoint pair made from the current linked files"
    if not link.shot:
        raise LinkError("Attach the original shot first")
    if not shot_path:
        raise LinkError(invalid)

    def key(path, base):
        start = os.path.splitext(os.path.basename(base))[0] + "-checkpoint-"
        stem = os.path.splitext(os.path.basename(path))[0]
        token = stem[len(start):] if stem.startswith(start) else ""
        if os.path.dirname(path) != os.path.dirname(base) or not files.TOKEN.match(token):
            raise LinkError(invalid)
        return token

    if key(file, link.object) != key(shot_path, link.shot):
        raise LinkError(invalid)
    if lwo3.inspect(batch.read(link.object)) != link.remote:
        raise LinkError("The original object has pending edits. Receive them before switching copies")
    link.object = file
    attach(link, shot_path, batch)
    link.advance([])


def changes(link, action, channels, replace, local, remote):
    out = []
    for k in channels:
        here = link.local.get(k) != local.get(k)
        there = link.remote.get(k) != remote.get(k)
        src, dst = (here, there) if action == "send" else (there, here)
        if not replace and link.change(k, local, remote).startswith("nonOwner"):
            raise LinkError("%s changed outside its owner. Review channel ownership and "
                            "explicitly resolve the conflict" % k)
        if dst and not replace:
            raise LinkError("%s changed on the receiving side. Review status or "
                            "explicitly replace that channel" % k)
        if src or dst:
            out.append(k)
    return out


def update(host, action, file, shot_path, channels, replace, batch):
    from . import revisions, sync
    link = selected_link(host)
    if sync.paired_with([link]):
        raise LinkError("Stop Sync before changing a paired link")
    if action == "receive" and shot_path and link.shot and not shot.same_file(link.shot, shot_path):
        raise LinkError("Reconnect the linked shot before receiving from a different shot")
    files.checked(link.object, "lwo")
    path = files.checked(file, "lwo") if file else link.object
    if path != link.object and action not in ("reconnect", "checkpoint"):
        raise LinkError("Different object. Reconnect a matching copy first")
    raw = batch.read(path)
    remote = lwo3.inspect(raw)
    if action == "reconnect":
        # Saving the shot under a new name can keep the very same object
        # with unreceived Layout edits. Moving to a different file must
        # never make those edits disappear from the pending list.
        if not shot.same_file(link.object, path):
            if remote != link.remote:
                raise LinkError("Reconnect needs a copy matching the last linked revision")
            if os.path.exists(link.object) and lwo3.inspect(batch.read(link.object)) != link.remote:
                raise LinkError("The original object has pending Layout edits. Receive them first")
        elif remote["topology"] != link.remote["topology"]:
            raise LinkError("Layout changed topology or surface assignments")
        if link.shot and not shot_path:
            raise LinkError("Choose the matching shot too")
        link.object = path
        if shot_path:
            attach(link, shot_path, batch)
        following = revisions.followers(host, link, batch)
        commit(host, link, batch, following)
        return "Reconnected %s. %d other link(s) followed the shot." % (link.object, len(following))
    data, notes = export(host, link)
    local, native_only = inspect_local(host, link, data)
    if local.get("topology") != link.local.get("topology") or \
            remote.get("topology") != link.remote.get("topology"):
        raise LinkError("Topology, point order or layer identity changed. Create a separate link")
    if action == "checkpoint":
        checkpoint(link, path, shot_path, batch)
        commit(host, link, batch, revisions.followers(host, link, batch))
        return "Checkpoint linked. " + link.status(local, remote)
    if shot_path or link.shot:
        attach(link, shot_path or link.shot, batch)
    changed = changes(link, action, channels, replace, local, remote)
    if not changed:
        if shot_path:
            commit(host, link, batch)
        return "No changes. " + link.status(local, remote)
    summary, after_local, after_remote = transfer(
        host, link, action, changed, batch, raw, path, (data, notes, local, native_only))
    commit(host, link, batch)
    return "%s %s. %s%s" % ("Sent" if action == "send" else "Received", ", ".join(changed),
                            link.status(after_local, after_remote), summary)


def transfer(host, link, action, changed, batch, raw, path, here, stage_object=stage):
    """Moves the changed channels one way and advances the link; nothing
    is published or saved yet. `here` is (export, its notes, its
    fingerprints, native-only material edit). Gives (note, local, remote)."""
    data, notes, local, native_only = here
    _not_yet(changed)
    material_edit = "materials" in changed
    if action == "send" and material_edit and native_only:
        raise LinkError("Local shader edits have no LWO3 representation. "
                        "Send other channels separately")
    if action == "send" and material_edit:
        losses = shading.material_losses(notes)
        if losses:
            raise LinkError("Layout materials kept. Send other channels separately. " + " ".join(losses))
    if action == "send":
        merged = lwo3.merge(raw, data, changed)
        if material_edit:
            check_images(host, path, merged)
        after_local, after_remote = local, lwo3.inspect(merged)
        stage_object(link, merged, batch)
    else:
        # Materials come in through Operandi's own material layers.
        lwo3.merge(data, raw, [c for c in changed if c != "materials"])
        # Check the files are unchanged before touching the meshes.
        batch.publish()
        receive(host, link, path, changed)
        after_local, after_remote = lwo3.inspect(export(host, link)[0]), lwo3.inspect(raw)
    for key in changed:
        link.local[key] = after_local[key]
        link.remote[key] = after_remote[key]
    if material_edit:
        link.native_materials = materials.fingerprint(host, materials.used_tags(host, link.ids))
    link.advance(changed)
    note = ""
    if material_edit and action == "receive":
        note = " Surface values are approximate. The scene smoothing angle stays local."
    if material_edit and action == "send":
        note = "".join(" " + n.strip().rstrip(".") + "." for n in notes if n.strip())
    return note, after_local, after_remote


def owners(host, action, channels):
    link = selected_link(host)
    if action == "owners":
        return link.owner_summary()
    owner = {"ownOperandi": "operandi", "ownLayout": "layout",
             "shareOwnership": "shared"}[action]
    changed = [k for k in channels if link.state(k)["owner"] != owner]
    if changed:
        link.advance(changed)
        for key in changed:
            link.channel_state[key]["owner"] = owner
        save(host, link)
    return link.owner_summary()


ACTIONS = ("create", "import", "reconnect", "checkpoint", "status", "send", "sendModel",
           "sendAssignments", "cancelModel",
           "receive", "detach", "owners", "ownOperandi", "ownLayout", "shareOwnership")


def run(host, action, file="", shot_path="", channels="geometry", replace=False):
    """One LWO Link action. Returns the message for the panel's status
    line; raises LinkError, with nothing changed, when it refuses."""
    from . import revisions, sync
    if action == "cancelModel":
        revisions.cancel()
        return "Model check discarded. No files changed."
    if action in ("send", "sendModel", "sendAssignments", "status"):
        return files.all_or_nothing(host, lambda: revisions.run(
            host, action, file, shot_path, channel_list(channels), replace))
    revisions.cancel()
    if action not in ACTIONS:
        raise LinkError("Unknown LWO Link action")
    if action in ("detach", "ownOperandi", "ownLayout", "shareOwnership"):
        if sync.paired_selection(host):
            raise LinkError("Stop Sync before changing a paired link")
    if action == "detach":
        return detach(host)
    if action in ("owners", "ownOperandi", "ownLayout", "shareOwnership"):
        if file or shot_path or replace:
            raise LinkError("Channel ownership applies only to the selected link")
        return owners(host, action, channel_list(channels) if action != "owners" else [])
    batch = files.Batch()
    if action in ("create", "import"):
        return files.all_or_nothing(
            host, lambda: start(host, action, file, shot_path, batch))
    return files.all_or_nothing(host, lambda: update(
        host, action, file, shot_path, channel_list(channels), replace, batch))
