"""Layer pivots of an LWO3 object.

Operandi writes chosen items in their own coordinates (pivot zero, points
as the mesh stores them). An imported layer keeps its points relative to
its pivot, so the link puts the original file's pivot back: the LAYR
pivot as it was, and that pivot added to each of the layer's points and
its bounding box. Linked layers then line up with the original file.
"""
import struct

from .lwo3 import INVALID, LinkError, form, read

LWO3 = b"LWO3"


def _body(data):
    data = bytes(data)
    if data[:4] != b"FORM" or data[8:12] != LWO3:
        raise LinkError("Link requires an LWO3 object")
    return read(data[12:])


def chunk(id, body):
    out = id + struct.pack(">I", len(body)) + body
    return out + (b"\0" if len(body) % 2 else b"")


def pivots(data):
    """Each layer's pivot as the 12 bytes the file stores, in layer order."""
    out = []
    for c in _body(data):
        if c.id == b"LAYR":
            if len(c.data) < 16:
                raise LinkError(INVALID)
            out.append(bytes(c.data[4:16]))
    return out


def polygon_count(data):
    """How many polygons the object's FACE, PTCH and SUBD lists hold."""
    total = 0
    for c in _body(data):
        if c.id == b"POLS" and c.data[:4] in (b"FACE", b"PTCH", b"SUBD"):
            at = 4
            while at < len(c.data):
                n = struct.unpack(">H", c.data[at:at + 2])[0] & 0x03ff
                at += 2
                for _ in range(n):
                    at += 4 if c.data[at] == 0xff else 2
                total += 1
    return total


def _shift(values, pivot):
    count = len(values) // 4
    floats = struct.unpack(">%df" % count, values)
    moved = [f + pivot[i % 3] for i, f in enumerate(floats)]
    return struct.pack(">%df" % count, *moved)


def place(data, layer_pivots):
    """data with layer n at layer_pivots[n] (12-byte pivots, as pivots()
    gives them). data's own pivots must be zero: Operandi wrote it in
    item coordinates."""
    chunks = _body(data)
    if sum(1 for c in chunks if c.id == b"LAYR") != len(layer_pivots):
        raise LinkError("Linked layer count changed")
    if not any(any(struct.unpack(">3f", p)) for p in layer_pivots):
        return bytes(data)
    body = bytearray()
    layer = -1
    pivot = (0.0, 0.0, 0.0)
    for c in chunks:
        if c.id == b"LAYR":
            layer += 1
            # Operandi's axis turn can write -0, which is still zero.
            if any(struct.unpack(">3f", c.data[4:16])):
                raise LinkError(INVALID)
            pivot = struct.unpack(">3f", layer_pivots[layer])
            body += chunk(c.id, c.data[:4] + layer_pivots[layer] + c.data[16:])
        elif c.id in (b"PNTS", b"BBOX") and layer >= 0:
            if len(c.data) % 12:
                raise LinkError(INVALID)
            body += chunk(c.id, _shift(c.data, pivot))
        else:
            body += c.raw
    return form(LWO3, bytes(body))


def verify_base(host, ids, path):
    """The exporter reads evaluated meshes. A pose could otherwise replace
    the rest shape on send or hide a pending modeling edit on receive.
    Check in item space before restoring the original file pivots."""
    meshes = host.file_meshes(path)["meshes"]
    if len(meshes) != len(ids):
        raise LinkError("The exported layers do not match the selected meshes")
    for item, mesh in zip(ids, meshes):
        base = host.mesh_get(item)
        # LWO point coordinates are single precision and polygon groups
        # may be reordered by type. The point numbering must remain exact.
        if (len(base["points"]) != len(mesh["points"])
                or any(struct.unpack(">3f", struct.pack(">3f", *a)) != tuple(b)
                       for a, b in zip(base["points"], mesh["points"]))
                or sorted(map(tuple, base["polygons"])) != sorted(map(tuple, mesh["polygons"]))):
            raise LinkError("The exported shape differs from the base mesh. "
                            "Check the pose and Mesh Stack before updating this model")
