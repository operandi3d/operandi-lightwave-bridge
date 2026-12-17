"""Selective transfer between two complete, saved LWO3 objects.

The destination owns the chunk stream. Unrelated mesh data, object
metadata, scene dependencies and plug-in records are never rebuilt: a
transfer copies only the chunks of the chosen channels.

inspect() fingerprints each channel of an object; merge() copies the
chosen channels from one object into another and checks the result.
"""
import hashlib
import math
import struct

from . import surfaces

INVALID = "Invalid or unsupported linked LWO3 object"
CHANNELS = ("geometry", "uv", "weights", "morphs", "materials")
MAP_CHANNELS = ("uv", "weights", "morphs")
# Vertex map kinds this link carries: (channel, values per entry).
MAP_TYPES = {b"TXUV": ("uv", 2), b"WGHT": ("weights", 1),
             b"MORF": ("morphs", 3), b"SPOT": ("morphs", 3)}


class LinkError(Exception):
    """A refusal the person can act on. Nothing was written."""


def digest(data):
    return hashlib.sha256(bytes(data)).hexdigest()


class Chunk(object):
    __slots__ = ("id", "raw", "data")

    def __init__(self, id, raw, data):
        self.id, self.raw, self.data = id, raw, data


class Reader(object):
    """Big-endian reads from one chunk body."""

    def __init__(self, data):
        self.data = memoryview(bytes(data))
        self.at = 0

    def empty(self):
        return self.at >= len(self.data)

    def left(self):
        return len(self.data) - self.at

    def take(self, n):
        if n < 0 or self.at + n > len(self.data):
            raise LinkError(INVALID)
        out = bytes(self.data[self.at:self.at + n])
        self.at += n
        return out

    def word(self):
        return struct.unpack(">H", self.take(2))[0]

    def vx(self):
        a = self.word()
        if a < 0xff00:
            return a
        return ((a & 255) << 16) | self.word()

    def string(self):
        rest = bytes(self.data[self.at:])
        end = rest.find(b"\0")
        if end < 0:
            raise LinkError(INVALID)
        size = end + 1
        size += size % 2
        return self.take(size)[:end]


def read(data):
    """The chunks of an IFF body: id, length, data, a pad byte when odd."""
    out = []
    src = Reader(data)
    while not src.empty():
        start = src.at
        id = src.take(4)
        length = struct.unpack(">I", src.take(4))[0]
        body = src.take(length)
        src.take(length % 2)
        out.append(Chunk(id, bytes(src.data[start:src.at]), body))
    return out


def form(id, body):
    length = len(body) + 4
    if length > 0xffffffff:
        raise LinkError("Linked LWO3 exceeds the FORM length limit")
    out = b"FORM" + struct.pack(">I", length) + id + body
    if length % 2:
        out += b"\0"
    return out


def put(out, data):
    """Length-prefixed, so empty maps and holes still change a fingerprint."""
    out += struct.pack(">Q", len(data))
    out += data


def values(data):
    """Float32 values with -0 folded to 0. Refuses NaN and infinity."""
    if len(data) % 4:
        raise LinkError(INVALID)
    out = bytearray()
    for i in range(0, len(data), 4):
        word = data[i:i + 4]
        f = struct.unpack(">f", word)[0]
        if not math.isfinite(f):
            raise LinkError(INVALID)
        out += b"\0\0\0\0" if f == 0.0 else word
    return bytes(out)


class Layer(object):
    def __init__(self, id):
        self.id = id
        self.points = None
        self.bbox = False
        self.polygons = []   # one list of faces per POLS chunk
        self.tags = {}       # (POLS number, polygon) -> TAGS index

    def faces(self, data):
        if self.points is None:
            raise LinkError(INVALID)
        src = Reader(data)
        if src.take(4) not in (b"FACE", b"PTCH", b"SUBD"):
            raise LinkError(INVALID)
        faces = []
        while not src.empty():
            n = src.word() & 0x03ff
            if n < 3:
                raise LinkError(INVALID)
            face = []
            for _ in range(n):
                p = src.vx()
                if p >= self.points or p in face:
                    raise LinkError(INVALID)
                face.append(p)
            faces.append(face)
        self.polygons.append(faces)

    def tag(self, data):
        src = Reader(data)
        if src.take(4) != b"SURF":
            return
        if not self.polygons:
            raise LinkError(INVALID)
        faces = self.polygons[-1]
        while not src.empty():
            poly = src.vx()
            id = src.word()
            key = (len(self.polygons), poly)
            if poly >= len(faces) or key in self.tags:
                raise LinkError(INVALID)
            self.tags[key] = id


class Object(object):
    """One parsed LWO3 file: its chunks, which chunks carry which channel,
    and a fingerprint per channel."""

    def __init__(self, data):
        self.chunks = []
        # chunk index -> slot; a slot is (layer, POLS number or None, channel)
        self.slots = {}
        self.replacements = {}  # slot -> [raw chunk bytes]
        self.maps = {}          # (layer, kind, name) -> {(point, group, face): bytes}
        self.surfaces = surfaces.Surfaces()
        self.hashes = {}
        self._parse(data)

    def _record(self, index, slot):
        self.slots[index] = slot
        self.replacements.setdefault(slot, []).append(self.chunks[index].raw)

    def _map(self, layer, index, chunk):
        src = Reader(chunk.data)
        kind = src.take(4)
        if kind not in MAP_TYPES:
            return
        channel, dim = MAP_TYPES[kind]
        if src.word() != dim:
            raise LinkError(INVALID)
        name = src.string()
        if not name:
            raise LinkError(INVALID)
        corner = chunk.id == b"VMAD"
        if corner and channel != "uv":
            raise LinkError("Per-corner weights and morphs cannot be linked safely")
        # VMAD indices are relative to one POLS chunk.
        group = len(layer.polygons) if corner else None
        slot = (layer.id, group, channel)
        entries = self.maps.setdefault((layer.id, kind, name), {})
        while not src.empty():
            p = src.vx()
            if p >= layer.points:
                raise LinkError(INVALID)
            face = 0
            if corner:
                face = src.vx()
                faces = layer.polygons[-1] if layer.polygons else []
                if face >= len(faces) or p not in faces[face]:
                    raise LinkError(INVALID)
            key = (p, group, face)
            if key in entries:
                raise LinkError(INVALID)
            entries[key] = values(src.take(4 * dim))
        # Layout precedes each map with its map attributes.
        if index > 0 and self.chunks[index - 1].id == b"VMPA":
            self._record(index - 1, slot)
        self._record(index, slot)

    def _parse(self, data):
        outer = read(data)
        if len(outer) != 1 or outer[0].id != b"FORM" or not outer[0].data.startswith(b"LWO3"):
            raise LinkError(INVALID)
        self.chunks = read(outer[0].data[4:])
        self.tags, self.layers = [], {}
        tags, layers, active = self.tags, self.layers, None
        positions, topology = bytearray(), bytearray()
        for i, c in enumerate(self.chunks):
            if c.id == b"TAGS":
                src = Reader(c.data)
                while not src.empty():
                    tags.append(src.string())
            elif c.id == b"LAYR":
                src = Reader(c.data)
                id = src.word()
                src.word()
                topology += b"LAYR" + struct.pack(">H", id) + values(src.take(12))
                src.string()
                if src.left() not in (0, 2) or id in layers:
                    raise LinkError(INVALID)
                layers[id] = Layer(id)
                active = id
            elif c.id == b"FORM":
                self.surfaces.add(i, c)
            elif c.id in (b"PNTS", b"BBOX", b"POLS", b"VMAP", b"VMAD", b"PTAG"):
                if active is None:
                    raise LinkError(INVALID)
                layer = layers[active]
                slot = (layer.id, None, "geometry")
                if c.id == b"PNTS":
                    if len(c.data) % 12 or layer.points is not None:
                        raise LinkError(INVALID)
                    layer.points = len(c.data) // 12
                    topology += struct.pack(">Q", len(c.data))
                    put(positions, values(c.data))
                    self._record(i, slot)
                elif c.id == b"BBOX":
                    if len(c.data) != 24 or layer.bbox or layer.points is None:
                        raise LinkError(INVALID)
                    values(c.data)
                    layer.bbox = True
                    self._record(i, slot)
                elif c.id == b"POLS":
                    layer.faces(c.data)
                    topology += b"POLS"
                    put(topology, c.data)
                elif c.id == b"PTAG":
                    layer.tag(c.data)
                else:
                    self._map(layer, i, c)
        if not layers or all(not any(l.polygons) for l in layers.values()):
            raise LinkError(INVALID)
        for id in sorted(layers):
            layer = layers[id]
            if layer.points is None:
                raise LinkError(INVALID)
            for (group, poly) in sorted(layer.tags):
                index = layer.tags[(group, poly)]
                if index >= len(tags):
                    raise LinkError(INVALID)
                name = tags[index]
                topology += b"PTAG" + struct.pack(">HQI", layer.id, group, poly)
                put(topology, name)
                self.surfaces.used.add(name)
        self.hashes["topology"] = digest(topology)
        self.hashes["geometry"] = digest(positions)
        self.hashes["materials"] = self.surfaces.fingerprint()
        for channel in MAP_CHANNELS:
            self.hashes[channel] = self._map_hash(channel)

    def map_keys(self, channel):
        return [k for k in sorted(self.maps) if MAP_TYPES[k[1]][0] == channel]

    def _map_hash(self, channel):
        out = bytearray()
        for key in self.map_keys(channel):
            layer, kind, name = key
            entries = self.maps[key]
            out += struct.pack(">H", layer) + kind
            put(out, name)
            out += struct.pack(">Q", len(entries))
            for (point, group, face) in sorted(entries, key=lambda k: (k[0], -1 if k[1] is None else k[1], k[2])):
                out += struct.pack(">IQI", point, group or 0, face)
                out += entries[(point, group, face)]
        return digest(out)


def inspect(data):
    """A fingerprint for topology and for each channel of an LWO3 file."""
    return dict(Object(data).hashes)


def merge(base, incoming, channels):
    """base with the chosen channels taken from incoming. Both must share
    topology; the result is checked channel by channel before it returns."""
    old, new = Object(base), Object(incoming)
    if old.hashes["topology"] != new.hashes["topology"]:
        raise LinkError("Linked topology, layer pivots, point order or surface assignments changed")
    selected = set()
    for channel in channels:
        if channel not in CHANNELS:
            raise LinkError("Unknown object channel '%s'" % channel)
        if old.hashes[channel] == new.hashes[channel]:
            continue
        if channel != "geometry" and channel != "materials" and \
                old.map_keys(channel) != new.map_keys(channel):
            raise LinkError("Linked %s map names or types changed. "
                            "Reconnect to change dependencies" % channel)
        selected.add(channel)
    if not selected:
        return bytes(base)
    changed = {}
    if "materials" in selected:
        if old.map_keys("uv") != new.map_keys("uv"):
            raise LinkError("Linked material UV sets changed")
        changed = old.surfaces.update(new.surfaces)
    body = bytearray()
    layer, polys = 0, 0
    for i, c in enumerate(old.chunks):
        if i in changed:
            body += changed[i]
            continue
        if c.id == b"LAYR":
            layer = Reader(c.data).word()
            polys = 0
        slot = old.slots.get(i)
        if slot is not None and slot[2] in selected:
            if c.id == b"PNTS":
                _append(body, new, slot)
        else:
            body += c.raw
        # A seam can appear or disappear: insert records in their owning
        # block even when the destination had none there.
        if c.id in (b"PNTS", b"POLS"):
            group = None
            if c.id == b"POLS":
                polys += 1
                group = polys
            for channel in sorted(selected):
                if channel in MAP_CHANNELS:
                    _append(body, new, (layer, group, channel))
    out = form(b"LWO3", bytes(body))
    check = inspect(out)
    for key, value in check.items():
        expected = new.hashes if key in selected else old.hashes
        if value != expected[key]:
            raise LinkError("Linked %s verification failed" % key)
    return out


def _append(body, new, slot):
    for part in new.replacements.get(slot, ()):
        body += part
