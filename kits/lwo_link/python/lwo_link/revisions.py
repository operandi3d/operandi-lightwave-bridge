"""Publish selected object edits against one snapshot of a saved Layout shot."""
import os

from . import files, lwo3, object_link as link, shading, shot, sync, topology
from .lwo3 import LinkError

RECHECK = "Use Check Changes on the current selection before sending these models"
ONE_SHOT = "Choose linked meshes in one saved Layout shot. Reconnect the matching files first"
_review = None


def cancel():
    global _review
    _review = None


def _same_shot(a, b):
    if a and b:
        return shot.same_file(a, b)
    return False


def _collect(host, file, shot_path):
    """Group original items by link. Duplicates inherit tags, never authority."""
    items = host.items()
    tagged = {i["id"]: (i.get("tags") or {}).get(link.TAG) for i in items}
    selected = [i["id"] for i in items if i.get("selected")]
    if not selected or any(not tagged[i] for i in selected):
        raise LinkError(link.MISSING)
    chosen = {}
    for item in selected:
        value = tagged[item]
        if value not in chosen:
            chosen[value] = link.Link.from_json(value)
        if item not in chosen[value].ids:
            raise LinkError(link.INVALID)
    first = next(iter(chosen.values()))
    if file and (len(chosen) > 1 or files.checked(file, "lwo") != first.object):
        raise LinkError("Different object. Reconnect a matching copy first")
    if len(chosen) > 1 and any(not _same_shot(r.shot, first.shot) for r in chosen.values()):
        raise LinkError(ONE_SHOT)
    source = shot_path or first.shot
    if source:
        files.checked(source, "lws")
    # Follow the new shot even for unselected objects. A later send from a
    # different mesh must build on this one. Leave its object and edits alone.
    following = {}
    if source:
        for item, value in tagged.items():
            if not value or value in chosen or value in following:
                continue
            other = link.Link.from_json(value)
            if item in other.ids and (_same_shot(other.shot, first.shot)
                                      or _same_shot(other.shot, source)):
                following[value] = other
    seen = set()
    for value, record in list(chosen.items()) + list(following.items()):
        if any(tagged.get(i) != value for i in record.ids):
            raise LinkError(link.INVALID)
        path = files.checked(record.object, "lwo")
        try:
            stat = os.stat(path)
            name = (stat.st_dev, stat.st_ino)
        except OSError:
            # Reconnect can point a missing original at its new location.
            name = os.path.normcase(os.path.realpath(path))
        if name in seen:
            raise LinkError("Two links refer to the same Layout object. Resolve the duplicate first")
        seen.add(name)
    return list(chosen.values()), list(following.values()), source


def followers(host, adopted, batch, *, paired=False):
    """Move the other links only if the destination still loads their
    original objects with the same IDs and layer numbers. The selected
    link may already name a new, as yet unpublished, object."""
    if not adopted.shot:
        return []
    chosen, following, _ = _collect(host, "", adopted.shot)
    if not paired and sync.paired_with(chosen + following):
        raise LinkError("Stop Sync before changing this shot")
    scene = batch.read(adopted.shot)
    for other in following:
        if shot.same_file(adopted.object, other.object):
            raise LinkError("Two links would refer to the same Layout object")
        link.attach(other, adopted.shot, batch, scene)
    return following


def require_atomic_tags(host, records):
    """Check that the host can commit multiple tags without changing selection."""
    if sum(len(record.ids) for record in records) <= 1:
        return False
    if (getattr(host, "PUT_ITEMS_TAG_ONLY_PRESERVES_SELECTION", False) is not True
            or not callable(getattr(host, "put_items", None))):
        raise LinkError("This Operandi build cannot update several linked meshes together "
                        "in an open Layout shot. Use a saved revision")
    return True


def publish(host, batch, records, *, atomic=False):
    records = tuple(records)
    put_tags = atomic and require_atomic_tags(host, records)

    def commit():
        if put_tags:
            entries = []
            for record in records:
                tags = {link.TAG: record.to_json()}
                entries.extend({"item": item, "tags": tags} for item in record.ids)
            host.put_items(entries, label="Update Layout links")
            return
        with host.undo_group("Update Layout links"):
            for record in records:
                link.save(host, record)

    batch.publish(commit)


class Revision:
    def __init__(self, host, file, shot_path):
        self.chosen, self.following, self.source = _collect(host, file, shot_path)
        if shot_path and self.chosen[0].shot and not _same_shot(shot_path, self.chosen[0].shot):
            raise LinkError("Reconnect the linked shot before changing the source")
        self.records = self.chosen + self.following
        self.batch = files.Batch()
        self.scene = self.batch.read(self.source) if self.source else None
        self.inputs = [self.source, tuple(r.to_json() for r in self.records), len(self.chosen)]
        self.suffix = files.unique()
        self.results = []
        self.notes = []
        self.summary = []
        self.rebuilt_faces = False
        if self.source:
            self.summary.append("Source shot  " + self.source)
            for record in self.records:
                link.attach(record, self.source, self.batch, self.scene)
        for record in self.following:
            self.summary.append("Keep  " + record.object)

    def stage_object(self, record, data, batch):
        new = files.sibling(record.object, self.suffix, "lwo")
        batch.add(new, data)
        if self.scene is not None:
            self.scene = shot.stage(self.scene, record.object, new, os.path.dirname(self.source))
        record.object = new
        self.results.append(new)

    def inspect(self, host, record, action, channels, replace):
        raw = self.batch.read(record.object)
        saved = lwo3.Object(raw)
        remote = saved.hashes
        if remote["topology"] != record.remote["topology"]:
            raise LinkError("Layout changed topology or surface assignments. Keep both files "
                            "and review the Layout model separately")
        data, notes = link.export(host, record)
        exported = lwo3.Object(data)
        local, native_only = link.inspect_local(host, record, exported)
        self.inputs.append((lwo3.digest(data), native_only))
        self.summary.append("%s — revision %d, %d layer(s), %d shot use(s)" %
                            (record.object, record.revision, len(record.ids), len(record.targets)))
        if record.targets:
            self.summary.append("Layout items and layers  " + ", ".join(record.targets))
        changed_topology = local["topology"] != record.local["topology"]
        summary = record.summary(local, remote)
        if not changed_topology or summary != "up to date":
            self.summary.append(summary)
        if action == "status":
            self.summary.extend(shading.crease_notes(host, record.ids))
            self.summary.extend(shading.differences(exported, saved))
            if record.change("materials", local, remote) != "clean":
                self.summary.extend("Material transfer blocked. " + note
                                    for note in shading.material_losses(notes))
        del exported, saved
        if changed_topology:
            if action == "send":
                raise LinkError("Topology or assignments changed. Use Check Changes, then "
                                "Send Model Changes to update the faces")
            result, keys, details = topology.rebuild(record, raw, data, self.scene, action)
            if "geometry" in keys:
                self.rebuilt_faces = True
            self.summary.extend(details)
            if action != "status":
                after = lwo3.inspect(result)
                for key in keys:
                    record.local[key], record.remote[key] = local[key], after[key]
                record.advance(["geometry"] + (["uv"] if "uv" in keys else []))
                self.stage_object(record, result, self.batch)
            return True
        if action not in ("status", "sendAssignments"):
            changed = link.changes(record, "send", channels, replace, local, remote)
            if changed:
                note, _, _ = link.transfer(host, record, "send", changed, self.batch, raw,
                                            record.object, (data, notes, local, native_only),
                                            stage_object=self.stage_object)
                if note:
                    self.notes.append(note.strip())
        return False

    def publish(self, host):
        if self.source and self.results:
            new = files.sibling(self.source, self.suffix, "lws")
            self.batch.add(new, self.scene)
            for record in self.records:
                record.shot = new

        publish(host, self.batch, self.records)
        return ("\nOpen this shot in Layout  " + self.records[0].shot if self.source else "")


def run(host, action, file, shot_path, channels, replace):
    global _review
    previous = _review
    cancel()
    plan = Revision(host, file, shot_path)
    model_action = action in ("sendModel", "sendAssignments")
    if model_action and (replace or channels != ["geometry"]):
        raise LinkError("Model updates require geometry without a conflict override")
    if action != "status" and sync.paired_with(plan.records):
        raise LinkError("Stop Sync before advancing this shot")
    if replace and len(plan.chosen) > 1:
        raise LinkError("Resolve conflicts on one linked object at a time")
    remodeled = False
    for record in plan.chosen:
        try:
            if plan.inspect(host, record, action, channels, replace):
                remodeled = True
        except LinkError as error:
            raise LinkError("%s — %s" % (os.path.basename(record.object), error)) from error
    signature = (plan.inputs, plan.batch.inputs)
    if action == "status":
        _review = signature
        if remodeled and not plan.rebuilt_faces:
            plan.summary.append("Send Surface Assignments keeps point edits pending.")
        if remodeled:
            plan.summary.append("Send Model Changes updates geometry on all selected links. "
                                "Layout surfaces stay in place.")
        return "\n".join(plan.summary)
    if model_action and not remodeled:
        raise LinkError("No changed topology. Use Send to New Revision for point edits")
    if (remodeled or len(plan.chosen) > 1) and previous != signature:
        raise LinkError(RECHECK)
    if not plan.results and not shot_path:
        return "No changes. " + "\n".join(plan.summary)
    destination = plan.publish(host)
    sent = {"sendModel": "model changes", "sendAssignments": "surface assignments"}.get(
        action, ", ".join(channels))
    return ("Sent %s. Original files kept. " % sent
            + "\n".join(plan.results + plan.notes) + destination)
