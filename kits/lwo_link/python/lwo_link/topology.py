"""Rebuild indexed mesh data for simple props, retaining Layout's surfaces."""
import struct

from . import dependencies, layers, lwo3
from .lwo3 import LinkError

# Data indexed by the old points must not survive a topology change.
MESH = (b"PNTS", b"BBOX", b"POLS", b"PTAG", b"VMAP", b"VMAD", b"VMPA")
METADATA = (b"OTAG", b"TAGS", b"LAYR", b"DESC", b"TEXT", b"ICON", b"FORM")


def _blocks(obj):
    result = {}
    current = None
    for chunk in obj.chunks:
        if chunk.id == b"LAYR":
            current = []
            result[lwo3.Reader(chunk.data).word()] = current
        elif chunk.id not in METADATA:
            if current is None:
                raise LinkError("Cannot identify the layer for %r" % chunk.id)
            current.append(chunk)
    return result


def _polygons(block):
    return [c.data for c in block if c.id == b"POLS"]


def _check_block(block):
    for i, c in enumerate(block):
        if c.id == b"VMPA" and (i + 1 == len(block) or block[i + 1].id not in (b"VMAP", b"VMAD")):
            raise LinkError("Map attributes do not match a linked vertex map")
        if c.id not in MESH:
            raise LinkError("Unknown layer data %r may depend on the original topology" % c.id)
        if c.id == b"PTAG" and c.data[:4] != b"SURF":
            raise LinkError("Part or polygon tags need the original faces")
        if c.id in (b"VMAP", b"VMAD") and c.data[:4] != b"TXUV":
            kind = c.data[:4].decode("ascii", "replace")
            raise LinkError("The %s map may depend on the original points. "
                            "Use a separate link for this model" % kind)


def _surface_index(old):
    # The same material often has a different TAGS number after reordering
    # faces. Never import the temporary export's shaders or clip table.
    index = {}
    for i, name in enumerate(old.tags):
        if name in old.surfaces.used:
            if name in index:
                raise LinkError("Duplicate surface name in the Layout tag table")
            index[name] = i
    return index


def _remap(chunk, tags, index):
    if chunk.id != b"PTAG" or chunk.data[:4] != b"SURF":
        return chunk.raw
    src = lwo3.Reader(chunk.data)
    body = bytearray(src.take(4))
    while not src.empty():
        at = src.at
        src.vx()
        body += chunk.data[at:src.at]
        body += struct.pack(">H", index[tags[src.word()]])
    return layers.chunk(b"PTAG", bytes(body))


def _assignments(obj, key):
    return {face: obj.tags[tag] for face, tag in obj.layers[key].tags.items()}


def _rebuild(old, new, blocks, changed):
    index = _surface_index(old)
    body = bytearray()
    layer = None
    replacements = {}
    reassign = {k for k in blocks if k not in changed and _assignments(old, k) != _assignments(new, k)}
    for key, block in blocks.items():
        if key not in reassign:
            continue
        group = 0
        for c in block:
            if c.id == b"POLS":
                group += 1
            if c.id == b"PTAG" and c.data[:4] == b"SURF":
                if (key, group) in replacements:
                    raise LinkError("Ambiguous surface assignment blocks")
                replacements[key, group] = _remap(c, new.tags, index)
    for c in old.chunks:
        if c.id == b"LAYR":
            layer = lwo3.Reader(c.data).word()
            group = 0
        if layer in changed and c.id in MESH:
            if c.id == b"PNTS":
                for part in blocks[layer]:
                    body += _remap(part, new.tags, index)
            continue
        if c.id == b"POLS":
            group += 1
        if layer in reassign and c.id == b"PTAG" and c.data[:4] == b"SURF":
            replacement = replacements.pop((layer, group), None)
            if replacement is None:
                raise LinkError("Surface assignments no longer match this layer")
            body += replacement
        else:
            body += c.raw
    return lwo3.form(b"LWO3", bytes(body))


def _allowed(link, key, remote):
    if link.owner(key) == "layout":
        raise LinkError("Layout owns %s. Review channel ownership before changing topology" % key)
    if remote[key] != link.remote[key]:
        raise LinkError("Layout changed %s. Resolve the pending edit before changing topology" % key)


def rebuild(link, raw, data, scene, action="sendModel"):
    """Return a verified object, the channels it replaces and review details."""
    old, new = lwo3.Object(raw), lwo3.Object(data)
    if (list(old.layers) != list(new.layers) or layers.pivots(raw) != layers.pivots(data)):
        raise LinkError("Layer order or pivots changed. Restore the original layers")
    original, incoming = _blocks(old), _blocks(new)
    changed, detail = set(), []
    for key, layer in old.layers.items():
        other = new.layers[key]
        if layer.points != other.points or _polygons(original[key]) != _polygons(incoming[key]):
            for block in (original[key], incoming[key]):
                _check_block(block)
            counts = [sum(map(len, item.polygons)) for item in (layer, other)]
            if not counts[1]:
                raise LinkError("Cannot empty a linked layer")
            changed.add(key)
            detail.append("Layer %d — %d → %d points, %d → %d faces" %
                          (key + 1, layer.points, other.points, counts[0], counts[1]))
    if changed:
        if action == "sendAssignments":
            raise LinkError("The faces changed. Use Send Model Changes to rebuild their assignments")
        if not scene:
            raise LinkError("Attach the saved Layout shot to check for bones and point caches")
        dependencies.check(scene, link.targets, changed)
        if old.surfaces.dependent or new.surfaces.dependent:
            raise LinkError("Unknown surface or object dependencies. Keep the original topology")
        if old.map_keys("uv") != new.map_keys("uv"):
            raise LinkError("Changing topology requires the same named UV maps")
        if any(k[0] in changed for k in old.map_keys("uv")):
            _allowed(link, "uv", old.hashes)
            detail.append("Includes UVs on rebuilt layers")
    else:
        detail.append("Reassign faces to existing Layout surfaces")
    # Face assignments follow geometry ownership. A separate assignment
    # transfer can leave point edits pending on either side.
    assignments_only = not changed and (action in ("sendAssignments", "status")
                                        or new.hashes["geometry"] == link.local.get("geometry"))
    if assignments_only:
        if link.owner("geometry") == "layout":
            raise LinkError("Layout owns geometry, including face assignments")
    else:
        _allowed(link, "geometry", old.hashes)
    if new.surfaces.used - old.surfaces.used:
        raise LinkError("Assign new faces to surfaces already used by this Layout object")
    if old.surfaces.used != new.surfaces.used:
        # Dropping the final use of a surface would also change the material
        # fingerprints. Do not accept unrelated shader edits by advancing them.
        raise LinkError("Keep at least one face assigned to each existing surface")
    built = _rebuild(old, new, incoming, changed)
    result = built if assignments_only else lwo3.merge(built, data, ["geometry"])
    after = lwo3.inspect(result)
    keys = ["topology"] if assignments_only else ["topology", "geometry"]
    if old.hashes["uv"] != after["uv"]:
        if after["uv"] != new.hashes["uv"]:
            raise LinkError("Send UV edits on other layers separately before remodeling")
        keys.append("uv")
    for channel, value in after.items():
        expected = new if channel in keys else old
        if value != expected.hashes[channel]:
            raise LinkError("Could not verify %s after rebuilding the model" % channel)
    return result, keys, detail
