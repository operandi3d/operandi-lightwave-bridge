"""Create a new Layout scene and its matching local LWO3 layers."""
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile

from . import files, frame_copies, layers, lwo3, materials, object_link, rig, shading, shot
from .lwo3 import LinkError

MDD_LIMIT = 256 * 1024 * 1024
LOAD_LAYER = re.compile(rb"[ \t]*LoadObjectLayer[ \t]+([0-9]+)[ \t]+")


def _layers(raw, format):
    if raw[:4] != b"FORM" or raw[8:12] != format or int.from_bytes(raw[4:8], "big") + 8 != len(raw):
        raise LinkError("Unexpected object format in the scene export")
    out = {}
    current = None
    for chunk in lwo3.read(raw[12:]):
        data = chunk.data
        if chunk.id == b"LAYR":
            if len(data) < 18:
                raise LinkError("Expected a local object layer without a layer parent")
            name_data = lwo3.Reader(data[16:])
            name = name_data.string()
            if not name_data.empty():
                raise LinkError("Expected a local object layer without a layer parent")
            number = int.from_bytes(data[:2], "big") + 1
            if number != len(out) + 1 or any(struct.unpack(">3f", data[4:16])):
                raise LinkError("Exported object layers have unexpected indices or pivots")
            current = {"name": name, "points": None, "polygons": []}
            out[number] = current
        elif chunk.id in (b"PNTS", b"POLS"):
            if current is None:
                raise LinkError("Exported object geometry has no layer")
            if chunk.id == b"PNTS":
                if current["points"] is not None or len(data) % 12:
                    raise LinkError("Invalid point buffer in an exported object layer")
                current["points"] = data
            else:
                current["polygons"].append(data)
    return out


def _mesh_order(scene_entries, geometry):
    """The writer numbers every mesh layer in the exact requested item order."""
    meshes = [item for item in scene_entries if item["kind"] == "mesh"]
    if len(geometry) != len(meshes):
        raise LinkError("The scene exported extra/missing layers. Check instances and Mesh Stacks")
    mapping = {}
    for number, item in enumerate(meshes, start=1):
        if geometry[number]["name"] != item["name"].encode("utf-8"):
            raise LinkError("The scene exported layers in an unexpected order")
        mapping[number] = item["id"]
    return mapping


def _rewrite_loads(raw, old_object, final_object, scene_dir, layer_map):
    """Rewrite the exact generated top-level loads, keeping IDs and all motion."""
    refs = shot._select(raw, str(old_object), str(scene_dir), None)
    found_layers = [int(ref.key.split(":")[1]) for ref in refs]
    if len(found_layers) != len(layer_map) or set(found_layers) != set(layer_map):
        raise LinkError("Scene load records do not match the object layers")
    path = shot._absolute_object(final_object).replace("\\", "/").encode("utf-8")
    data, start, targets = bytearray(), 0, {}
    for ref in refs:
        line_begin = raw.rfind(b"\n", start, ref.start) + 1
        match = LOAD_LAYER.match(raw, line_begin, ref.start)
        old_layer = int(ref.key.split(":")[1])
        new_layer = layer_map[old_layer]
        if match is None or int(match[1]) != old_layer:
            raise LinkError("Invalid object layer record in the scene export")
        target = f"{ref.key.split(':')[0]}:{new_layer}"
        targets[new_layer] = target
        data += raw[start:match.start(1)]
        data += str(new_layer).encode("ascii")
        data += raw[match.end(1):ref.start]
        data += b":" + path[1:] if ref.mac and path.startswith(b"/") else path
        start = ref.end
    data += raw[start:]
    return bytes(data), targets


def _geometry(host, folder, entries, scene_items, mesh_ids=None):
    source_scene = folder / "Host export.lws"
    source_obj = source_scene.with_suffix(".lwo")
    scene_notes = host.export_file(source_scene, format="lws", items=scene_items) or []
    if not source_obj.is_file():
        raise LinkError("The scene contains no polygon meshes to export")
    data = source_scene.read_bytes()
    if data.splitlines()[:2] != [b"LWSC", b"8"]:
        raise LinkError("This export needs an Operandi build that writes LWSC 8 scenes")
    source_layers = _layers(source_obj.read_bytes(), b"LWO2")
    ids_by_layer = _mesh_order(entries, source_layers)
    loaded_ids = [item for number, item in ids_by_layer.items() if source_layers[number]["polygons"]]
    if mesh_ids is None:
        mesh_ids = loaded_ids
    if not mesh_ids or len(mesh_ids) != len(loaded_ids) or set(mesh_ids) != set(loaded_ids):
        raise LinkError("Choose all of the polygon meshes exported by the scene")
    companion = folder / "Linked export.lwo"
    object_notes = host.export_file(companion, format="lwo3", items=mesh_ids, local=True) or []
    lwo = companion.read_bytes()
    local = _layers(lwo, b"LWO3")
    by_id = {id: number for number, id in enumerate(mesh_ids, start=1)}
    layer_map = {number: by_id[item] for number, item in ids_by_layer.items() if item in by_id}
    if len(local) != len(mesh_ids) or any(source_layers[a] != local[b] for a, b in layer_map.items()):
        raise LinkError("LWS and LWO3 exported different names, points or ordered polygons")
    notes = [note for note in scene_notes if not note.startswith("Objects written to ")]
    return data, source_obj, lwo, companion, local, mesh_ids, layer_map, notes + object_notes


def _range(data):
    fields = {}
    for line in data.splitlines():
        words = line.split()
        if words and words[0] in (b"FirstFrame", b"LastFrame", b"FramesPerSecond"):
            if len(words) != 2 or words[0] in fields:
                raise LinkError("Invalid LightWave frame range")
            fields[words[0]] = words[1]
    try:
        first, last, fps = int(fields[b"FirstFrame"]), int(fields[b"LastFrame"]), float(fields[b"FramesPerSecond"])
    except (KeyError, ValueError) as error:
        raise LinkError("Invalid LightWave frame range") from error
    if last < first or not math.isfinite(fps) or fps <= 0:
        raise LinkError("Invalid LightWave frame range")
    return first, last, fps


def _same_points(data, points):
    return data == points or all(a == b for (a,), (b,) in
                                 zip(struct.iter_unpack(">f", data), struct.iter_unpack(">f", points)))


def _bake(host, temp, item, points, first, last, fps):
    frames, count = last - first + 1, len(points) // 12
    expected = 8 + 4 * frames + 12 * frames * count
    if expected > MDD_LIMIT:
        raise LinkError(f"Mesh {item}'s point cache needs {expected:,} bytes. The limit is 256 MiB")
    host.run("operandi.mdd.export", item=item, filename=str(temp),
             space="layout-object", first=first, last=last)
    if temp.stat().st_size != expected:
        raise LinkError(f"Mesh {item}'s point cache size doesn't match the exported object")
    result = temp.read_bytes()
    if struct.unpack_from(">II", result) != (frames, count):
        raise LinkError(f"Mesh {item}'s point cache has the wrong frame or point count")
    end_times = 8 + 4 * frames
    times = struct.iter_unpack(">f", result[8:end_times])
    if any(abs(actual - frame / fps) > max(1e-6, abs(frame / fps) * 2e-7)
           or not math.isfinite(actual) for frame, (actual,) in enumerate(times, start=first)):
        raise LinkError(f"Mesh {item}'s point cache timestamps differ from the scene")
    if not _same_points(result[end_times:end_times + 12 * count], points):
        raise LinkError(f"Mesh {item}'s first cache sample differs from the LWO3 points. "
                        "Check the up axis, pivot and first frame")
    return result


def _validate_scope(entries, scene_items):
    if scene_items is None:
        return entries
    by_id = {item["id"]: item for item in entries}
    if len(scene_items) != len(set(scene_items)) or not set(scene_items) <= by_id.keys():
        raise LinkError("The requested scene items are invalid")
    selected = [by_id[id] for id in scene_items]
    selected_ids = set(scene_items)
    if any(item.get("parent") is not None and item["parent"] not in selected_ids for item in selected):
        raise LinkError("Include the parent of every exported item so it keeps its motion")
    return selected


def _with_export_frame(host, item, enabled, work):
    if not enabled:
        return work()
    # Setting time discards pending edits across the whole document, even
    # when they belong to an item outside this export. Never do that here.
    state = host.query("operandi.anim.query", item=item)
    if state["pending"]:
        raise LinkError("Apply or discard pending key edits on all items before baking motion")
    if state["playing"] or state["job"]:
        raise LinkError("Stop playback and finish the animation job before baking motion")
    time = host.anim_get(item)["time"]
    num, den = time["rate"]
    ticks_per_second = time["ticks_per_second"]
    first = time["start"] * num // (den * ticks_per_second)
    if first == state["frame"]:
        return work()
    # At custom frame rates the first integer tick of a frame may land
    # just beyond its exact rational time. Compare native ticks, not floats.
    def subframe(frame):
        frame_ticks = den * ticks_per_second
        tick = round(frame * frame_ticks / num)
        boundary = -((-round(frame) * frame_ticks) // num)
        return tick != boundary

    if state["snap"] and any(subframe(state[k]) for k in ("frame", "keyTime")):
        raise LinkError("Turn off Time Snap to keep subframe and key times while baking motion")
    try:
        host.set_time(first)
        return work()
    finally:
        host.run("operandi.time.set", time=state["seconds"])
        if state["keyTime"] != state["frame"]:
            host.run("operandi.time.keyTime", frame=state["keyTime"])


def _frame_set(batch, path, original, old, mapping, lwo, samples, first, last):
    chunks = lwo3.read(lwo[12:])
    frames = []
    for frame in range(first, last + 1):
        scene, model = frame_copies.paths(path, frame)
        shot_data = frame_copies.at_frame(original, frame)
        shot_data, _ = _rewrite_loads(shot_data, old, model, old.parent, mapping)
        batch.add(str(model), frame_copies.model_at(chunks, samples, frame - first))
        batch.add(str(scene), shot_data)
        frames.append((scene, model))
    if sum(len(data) for _, data in batch.outputs) > frame_copies.MAX_BYTES:
        raise LinkError("Frame copies exceed 256 MiB. Shorten the scene range")
    return frames


def prepare_scene(host, scene_path, *, scene_items=None, mesh_ids=None, cache_ids=(), link=True,
                  skeleton=None, frames=False):
    """Stage the model, shot and optional point caches without publishing files.

    Use *link=False* for finished deformation. Its .json maps each cache to
    the exact shot item and lists the MD Reader settings for manual attachment.
    """
    target = Path(files.checked(scene_path, "lws"))
    companion = Path(files.checked(target.with_suffix(".lwo"), "lwo"))
    if not target.parent.is_dir() or any(os.path.lexists(path) for path in (target, companion)):
        raise LinkError("Choose a new scene and object path in an existing folder")
    entries = _validate_scope(host.items(), scene_items)
    # None bakes every polygon layer, including parents. Empty parents are
    # exported as nulls. They have no points to cache.
    bake_all = frames or cache_ids is None
    pending_caches = set(cache_ids or ())
    if skeleton is not None and not link:
        raise LinkError("An editable skeleton requires a linked model")
    if link and (bake_all or pending_caches):
        raise LinkError("Use a render package to export point caches")
    if not entries:
        raise LinkError("There are no scene items to export")
    requested_mesh_ids = set(mesh_ids) if mesh_ids is not None else None
    if link and any(
        item["kind"] == "mesh" and object_link.TAG in (item.get("tags") or {})
        and (requested_mesh_ids is None or item["id"] in requested_mesh_ids)
        for item in entries
    ):
        raise LinkError("A mesh is already linked. Detach it before creating a new linked scene")
    ids = [item["id"] for item in entries]
    layers.verify_sources(host, [item["id"] for item in entries if item["kind"] == "mesh"])

    def prepare():
        batch = files.Batch()
        with tempfile.TemporaryDirectory(prefix=".lw-package-", dir=target.parent) as scratch:
            folder = Path(scratch)
            original, old, lwo, staged, local, model_ids, mapping, notes = _geometry(
                host, folder, entries, ids, mesh_ids)
            revised, targets = _rewrite_loads(original, old, companion, folder, mapping)
            notes.extend(shading.crease_notes(host, model_ids))
            first, last, fps = _range(original)
            if first < last and any("first 10,000 frames only" in note for note in notes):
                raise LinkError("Item motion was truncated. Choose a shorter scene range")
            if frames:
                frame_copies.check_size(last - first + 1, revised, lwo)
            else:
                batch.add(str(companion), lwo)
            if link:
                layers.verify_base(host, model_ids, staged)
                record = object_link.Link(
                    ids=model_ids, pivots=[bytes(12).hex()] * len(model_ids),
                    object=str(companion), shot=str(target), targets=sorted(targets.values()))
                record.local = lwo3.inspect(lwo)
                record.remote = dict(record.local)
                record.native_materials = materials.fingerprint(host, materials.used_tags(host, model_ids))
            else:
                record = None
            if skeleton is not None:
                if skeleton not in model_ids:
                    raise LinkError("Include the skinned mesh in the exported scene")
                layer = model_ids.index(skeleton) + 1
                owner = int(targets[layer].split(":")[0], 16)
                mesh = host.mesh_get(skeleton, data=True)
                rig.verify_weights(host, skeleton, mesh, staged, layer)
                section = rig.blocks(host, skeleton, owner, first=first / fps, mesh=mesh)
                revised = rig.insert(revised, owner, section)
                notes = [note for note in notes if not note.startswith(
                    "LWSC 8 export omits bone binding and skin controls.")]
                notes.append("The selected mesh gets its stored skin binding even if Skin is hidden. "
                             "Pose and key the bones in Layout. Joint controls and keys stay in Operandi.")
                if "BoneActive 0" in section.splitlines():
                    notes.append("Bones with empty weight maps are inactive. After painting their "
                                 "weights, reassign them in Layout or export a new skeleton.")
            if not pending_caches <= set(model_ids):
                raise LinkError("Every cached mesh must be exported in the scene")
            caches, samples = [], {}
            for layer, item in enumerate(model_ids, start=1):
                if not bake_all and item not in pending_caches:
                    continue
                name = f"{target.stem}-layer-{layer}.mdd"
                data = _bake(host, folder / name, item, local[layer]["points"], first, last, fps)
                if frames:
                    samples[layer] = data
                    continue
                batch.add(str(target.with_name(name)), data)
                caches.append({"file": name, "layout_item": targets[layer], "bytes": len(data)})
            if frames:
                pairs = _frame_set(batch, target, original, old, mapping, lwo, samples, first, last)
                return Prepared(batch, record, *pairs[0], model_ids, targets,
                                notes, caches, first, last, fps, pairs)
            if caches:
                manifest = {"first": first, "last": last, "fps": fps, "caches": caches,
                            "reader": "MD Reader", "space": "Object Space", "up": "Y-up",
                            "mapping": "Point Order", "units": "Meter", "frame_offset": 0,
                            "replay_percent": 100, "end_behavior": "Stop"}
                batch.add(str(target.with_suffix(".json")), json.dumps(manifest, indent=2).encode() + b"\n")
            batch.add(str(target), revised)
            return Prepared(batch, record, target, companion, model_ids, targets,
                            notes, caches, first, last, fps)

    return _with_export_frame(host, ids[0], bake_all or bool(pending_caches), prepare)


class Prepared:
    def __init__(self, batch, record, scene, companion, ids, targets, notes, caches, first, last, fps,
                 frames=()):
        self.batch = batch
        self.record = record
        self.ids = ids
        self.targets = targets
        self.scene, self.object = scene, companion
        self.notes, self.caches = notes, caches
        self.frames = frames
        self.first, self.last, self.fps = first, last, fps

    def signature(self):
        """Compare the actual bytes, paths and linked item identities after review."""
        outputs = [(name, lwo3.digest(data)) for name, data in self.batch.outputs]
        native = self.record.native_materials if self.record else None
        return self.ids, self.notes, native, outputs

    def publish(self, host):
        def bind():
            for scene, model in self.frames or [(self.scene, self.object)]:
                actual = shot.targets(scene.read_bytes(), model, scene.parent)
                if actual != sorted(self.targets.values()):
                    raise LinkError("Published scene uses unexpected object layers")
            if self.record:
                object_link.save(host, self.record)

        def publish():
            with host.undo_group("Create Layout scene"):
                self.batch.publish(bind)

        files.all_or_nothing(host, publish)
        return {"scene": str(self.scene), "object": str(self.object),
                "notes": self.notes, "caches": self.caches}
