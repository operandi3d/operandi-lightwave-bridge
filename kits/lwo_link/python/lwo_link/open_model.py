"""Prepare a plain linked model for an explicit Update Layout request."""
import os
from dataclasses import dataclass

from . import dependencies, files, lwo3, materials, object_link as link, revisions, shot, sync, topology
from .lwo3 import LinkError


class Unchanged(LinkError):
    """The local model matches the last verified revision."""


@dataclass(frozen=True)
class ModelUpdate:
    record: link.Link
    data: bytes
    changed: tuple
    topology: bool
    scene: bytes
    inputs: dict
    following: tuple
    _local: dict
    _remote: dict

    def next_link(self, object_path, shot_path, published=None):
        """Describe the new link without writing a file or changing a tag."""
        object_path = files.checked(object_path, "lwo")
        shot_path = files.checked(shot_path, "lws")
        record = link.Link.from_json(self.record.to_json())
        for original, path in ((record.object, object_path), (record.shot, shot_path)):
            if not shot.same_file(os.path.dirname(original), os.path.dirname(path)):
                raise LinkError("Choose a revision beside the original Layout file")
        if shot.same_file(record.object, object_path):
            raise LinkError("Choose a new Layout object for the update")
        # Applies the same path and alias checks as staging a saved revision.
        shot.stage(self.scene, record.object, object_path, os.path.dirname(record.shot))
        record.object, record.shot = object_path, shot_path
        record.local.update(self._local)
        record.remote = (dict(self._remote) if published is None
                         else _published_remote(self.data, published))
        record.advance(self.changed)
        return record


def _uv_equivalent(a, b):
    """Layout may move equal corner values to a point map when saving."""
    if a.maps.keys() != b.maps.keys():
        return False
    for key, first in a.maps.items():
        second = b.maps[key]
        layer = a.layers[key[0]]
        used = set()
        for group, faces in enumerate(layer.polygons, 1):
            for face, points in enumerate(faces):
                for point in points:
                    used.add(point)
                    corner, shared = (point, group, face), (point, None, 0)
                    if first.get(corner, first.get(shared)) != second.get(corner, second.get(shared)):
                        return False
        for point in set(p for p, _, _ in first.keys() | second.keys()) - used:
            shared = (point, None, 0)
            if first.get(shared) != second.get(shared):
                return False
    return True


def _published_remote(data, published):
    expected, actual = lwo3.Object(data), lwo3.Object(published)
    _plain(actual)
    for key in ("geometry", "topology", "weights", "morphs"):
        if expected.hashes[key] != actual.hashes[key]:
            raise LinkError("Layout's saved model changed %s during the update" % key)
    if expected.hashes["uv"] != actual.hashes["uv"] and not _uv_equivalent(expected, actual):
        raise LinkError("Layout's saved model changed UVs during the update")
    # Layout owns its shader representation. Keep the fingerprints of the
    # actual saved replacement as the next update's receiving baseline.
    return dict(actual.hashes)


def _original(host, ids):
    if len(ids) != 1:
        raise LinkError("Select one original linked mesh to update Layout")
    chosen, following, source = revisions._collect(host, "", "")
    if len(chosen) != 1 or chosen[0].ids != ids:
        raise LinkError("Update Layout requires one linked mesh in the saved shot")
    record = chosen[0]
    if not source or len(record.targets) != 1:
        raise LinkError("Attach a saved Layout shot with one use of this linked layer")
    if sync.paired_with(chosen + following):
        raise LinkError("Stop Sync before updating Layout")
    return record, following


def _plain(obj):
    if list(obj.layers) != [0]:
        raise LinkError("Update Layout requires a single object layer")
    if obj.surfaces.dependent:
        raise LinkError("Unknown surface or object dependencies. Use a saved revision")
    block = topology._blocks(obj)[0]
    topology._check_block(block)
    polygons = topology._polygons(block)
    if len(polygons) != 1 or polygons[0][:4] not in (b"FACE", b"PTCH", b"SUBD"):
        raise LinkError("Live Layout transfers require one polygon type per mesh: faces, SubDs or Catmull-Clark")


def _editable(host, item):
    state = host.query("operandi.anim.query", item=item)
    if state["pending"]:
        raise LinkError("Apply or discard pending key edits before updating Layout")
    if state["playing"] or state["job"]:
        raise LinkError("Stop playback and finish the animation job before updating Layout")
    if host.anim_get(item)["rig"]:
        raise LinkError("Update Layout requires a mesh without a rig")
    mesh = host.mesh_get(item, data=True)
    if any(mesh.get(key) for key in ("weights", "morphs", "colors", "creases")) or any(mesh.get("parts", [])):
        raise LinkError("Weight, morph, color, crease or part data needs a separate revision")


@dataclass(frozen=True)
class _Source:
    record: link.Link
    following: tuple
    batch: files.Batch
    raw: bytes
    saved: lwo3.Object
    scene: bytes
    exported: bytes
    local: dict


def _source(host, ids):
    record, following = _original(host, list(ids))
    batch = files.Batch()
    raw = batch.read(files.checked(record.object, "lwo"))
    scene = batch.read(files.checked(record.shot, "lws"))
    # attach normalizes paths and targets. Validate copies of the links.
    for current in (record, *following):
        link.attach(link.Link.from_json(current.to_json()), record.shot, batch, scene)
    dependencies.check(scene, record.targets, {0})
    _editable(host, record.ids[0])

    saved = lwo3.Object(raw)
    if saved.hashes != record.remote:
        raise LinkError("The saved Layout object has changes. Reconcile them before updating Layout")
    _plain(saved)
    exported, _ = link.export(host, record)
    incoming = lwo3.Object(exported)
    _plain(incoming)
    local, _ = link.inspect_local(host, record, incoming)
    # Adding faces can change the exported SMAN (smoothing angle) even
    # with the same native shader. Keep such differences pending. We send
    # no surface chunks and validate both names and native materials here.
    if any(local[key] != record.local.get(key) for key in ("weights", "morphs")) \
            or incoming.surfaces.used != saved.surfaces.used \
            or materials.fingerprint(host, materials.used_tags(host, record.ids)) != record.native_materials:
        raise LinkError("Pending weight, morph or material changes need a separate revision")
    return _Source(record, tuple(following), batch, raw, saved, scene, exported, local)


def _plan(source, incoming, expected, baseline, channels, remodeled):
    record = source.record
    channels = list(channels)
    if remodeled and "geometry" not in channels:
        channels.insert(0, "geometry")
    for channel in channels:
        if record.owner(channel) == "layout":
            raise LinkError("Layout owns %s. Review channel ownership before updating Layout" % channel)
    if not channels:
        raise Unchanged("No geometry or UV changes to update in Layout")
    data = (topology.rebuild(record, source.raw, incoming, source.scene)[0]
            if remodeled else source.raw)
    # An assignment-only rebuild keeps UVs, which can also have pending edits.
    data = lwo3.merge(data, incoming, channels)
    after = lwo3.inspect(data)
    keys = (*channels, "topology") if remodeled else tuple(channels)
    for key, fingerprint in after.items():
        wanted = expected[key] if key in keys else source.saved.hashes[key]
        if fingerprint != wanted:
            raise LinkError("Could not update %s without changing other model data" % key)
    for path in source.batch.inputs:
        source.batch.read(path)
    return ModelUpdate(record, data, tuple(channels), remodeled, source.scene,
                       dict(source.batch.inputs), source.following,
                       {k: baseline[k] for k in keys}, after)


def prepare(host, ids):
    """Read the linked source and build a revision without publishing it."""
    source = _source(host, ids)
    record, local = source.record, source.local
    channels = link.changes(record, "send", ("geometry", "uv"), False,
                            local, source.saved.hashes)
    remodeled = local["topology"] != record.local["topology"]
    return _plan(source, source.exported, local, local, channels, remodeled)


def _check_previous(record, previous):
    if (not isinstance(previous, link.Link)
            or any(getattr(previous, key) != getattr(record, key)
                   for key in ("token", "ids", "targets", "pivots", "native_materials"))
            or previous.revision + 1 != record.revision):
        raise LinkError("The previous Layout update no longer matches this link")
    for key, ext in (("object", "lwo"), ("shot", "lws")):
        prior = files.checked(getattr(previous, key), ext)
        current = getattr(record, key)
        if not shot.same_file(os.path.dirname(prior), os.path.dirname(current)):
            raise LinkError("The previous Layout update no longer matches this link")
    if shot.same_file(previous.object, record.object):
        raise LinkError("The previous Layout model must be a separate saved file")


def prepare_restore(host, ids, previous):
    """Stage the immediately preceding model using the current Layout surfaces."""
    source = _source(host, ids)
    record = source.record
    _check_previous(record, previous)
    if any(source.local[k] != record.local[k] for k in source.local if k != "materials"):
        raise LinkError("Finish or undo pending Operandi model edits before reverting Layout")
    raw = source.batch.read(previous.object)
    prior = lwo3.Object(raw)
    if prior.hashes != previous.remote:
        raise LinkError("The previous Layout model has changed since the update")
    _plain(prior)
    channels = [key for key in ("geometry", "uv")
                if (prior.hashes[key] != source.saved.hashes[key]
                    or previous.local[key] != record.local[key])]
    remodeled = prior.hashes["topology"] != source.saved.hashes["topology"]
    return _plan(source, raw, prior.hashes, previous.local, channels, remodeled)
