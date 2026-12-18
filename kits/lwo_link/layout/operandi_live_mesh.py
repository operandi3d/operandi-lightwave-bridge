"""Merge and verify saved snapshots of a single ordinary LWO3 prop.

The caller checks shot dependencies and performs the Layout transaction. This
module consumes bytes, makes no scene calls, and works with Python 2.7 and 3.
"""
from collections import OrderedDict
import math
import struct


_OBJECT_METADATA = (b"DESC", b"TEXT", b"ICON")
_MESH = (b"PNTS", b"BBOX", b"POLS", b"PTAG", b"VMAP", b"VMAD", b"VMPA")
_DEFAULT_MAP_ATTRIBUTES = b"\0\0\0\0\0\0\0\x06"
_MAX_SHORT_INDEX = 0xff00


class _Reader(object):
    def __init__(self, data):
        self.data = data
        self.at = 0

    def done(self):
        return self.at == len(self.data)

    def take(self, count):
        end = self.at + count
        if end > len(self.data):
            raise ValueError("Truncated LWO3 record")
        out = self.data[self.at:end]
        self.at = end
        return out

    def word(self):
        return struct.unpack(">H", self.take(2))[0]

    def index(self):
        word = self.word()
        if word < _MAX_SHORT_INDEX:
            return word
        return ((word & 255) << 16) | self.word()

    def name(self):
        end = self.data.find(b"\0", self.at)
        if end < 0:
            raise ValueError("Missing LWO3 string terminator")
        count = end - self.at
        return self.take(count + 1 + (count + 1) % 2)[:count]

    def floats(self, count):
        out = struct.unpack(">%df" % count, self.take(4 * count))
        if any(math.isnan(v) or math.isinf(v) for v in out):
            raise ValueError("Nonfinite LWO3 coordinate or angle")
        return out


def _chunks(data):
    src = _Reader(data)
    while not src.done():
        start = src.at
        kind, size = struct.unpack(">4sI", src.take(8))
        body = src.take(size)
        src.take(size % 2)
        yield kind, body, data[start:src.at]


def _chunk(kind, body):
    return kind + struct.pack(">I", len(body)) + body + b"\0" * (len(body) % 2)


def _name(name):
    return name + b"\0" * (1 + (len(name) + 1) % 2)


def _index(index):
    if index < _MAX_SHORT_INDEX:
        return struct.pack(">H", index)
    return struct.pack(">I", 0xff000000 | index)


def _faces(body, point_count):
    src = _Reader(body)
    kind = src.take(4)
    if kind not in (b"FACE", b"PTCH", b"SUBD"):
        raise ValueError("Unsupported polygon type for live Layout transfers")
    faces = []
    while not src.done():
        count = src.word()
        if not 3 <= count <= 1023:
            raise ValueError("Unsupported LWO3 polygon size or flags")
        face = tuple(src.index() for _ in range(count))
        if max(face) >= point_count or len(set(face)) != count:
            raise ValueError("Invalid LWO3 face point indices")
        faces.append(face)
    if not faces:
        raise ValueError("The live prop needs at least one face")
    return kind, faces


def _assignments(body, faces, tags):
    src = _Reader(body)
    if src.take(4) != b"SURF":
        raise ValueError("Polygon tags other than surface assignments block live updates")
    assignments = {}
    while not src.done():
        face, tag = src.index(), src.word()
        if face >= len(faces) or face in assignments or tag >= len(tags):
            raise ValueError("Invalid LWO3 face surface assignment")
        assignments[face] = tags[tag]
    if len(assignments) != len(faces):
        raise ValueError("Every live prop face needs a surface assignment")
    return assignments


def _surface(body):
    name = None
    for kind, data, _ in _chunks(body):
        if kind == b"    ":
            src = _Reader(data)
            if name is not None:
                raise ValueError("Duplicate LWO3 surface header")
            name = src.name()
            if src.name() or not src.done():
                raise ValueError("An inherited surface blocks live updates")
        elif kind == b"SMAN":
            src = _Reader(data)
            src.floats(1)
            if not src.done():
                raise ValueError("Invalid LWO3 smoothing angle")
        elif kind == b"FORM":
            # Validate all nested IFF bounds while retaining their complete data.
            _check_form(data)
    if not name:
        raise ValueError("Missing LWO3 surface name")
    return name


def _check_form(body):
    # Iterate explicitly so malformed deep forms also result in a ValueError.
    pending = [body]
    while pending:
        form = pending.pop()
        if len(form) < 4:
            raise ValueError("Missing LWO3 FORM type")
        pending.extend(data for kind, data, _ in _chunks(form[4:]) if kind == b"FORM")


class _Prop(object):
    def __init__(self, data):
        self.layer = None
        self.points = None
        self.faces = None
        self.polygon_type = None
        self.bounds = None
        self.assignments = None
        self.tags = None
        self.active_uv = None
        self.surfaces = {}
        self.clips = []
        self.metadata = []
        self.maps = {}
        self.map_chunks = OrderedDict()
        self.map_attrs = {}
        self.default_adaptive_levels = False
        self.mesh_records = {}
        self._read(data)

    def _read_default_adaptive_levels(self, kind, body, attrs):
        """Recognize Layout's regenerated, uniform default per-face APS map."""
        src = _Reader(body)
        if (self.default_adaptive_levels or kind != b"VMAD" or
                self.polygon_type not in (b"PTCH", b"SUBD") or
                attrs != _DEFAULT_MAP_ATTRIBUTES or src.take(4) != b"APSL" or
                src.word() != 1 or src.name() != b"APS.Level"):
            raise ValueError("Unsupported adaptive subdivision level map")
        entries = {}
        while not src.done():
            point, face = src.index(), src.index()
            if (face >= len(self.faces) or face in entries or point != self.faces[face][0]
                    or src.floats(1) != (3.0,)):
                raise ValueError("Custom adaptive subdivision levels require a saved revision")
            entries[face] = point
        if len(entries) != len(self.faces):
            raise ValueError("Incomplete adaptive subdivision level map")
        # Native PTCH/SUBD evaluation regenerates every default level from
        # the shot settings, which the scene comparator preserves exactly.
        # Do not carry obsolete face indices into a replacement cage.
        self.default_adaptive_levels = True

    def _read_map(self, kind, body, raw, attrs):
        if body[:4] == b"APSL":
            self._read_default_adaptive_levels(kind, body, attrs)
            return
        src = _Reader(body)
        if src.take(4) != b"TXUV" or src.word() != 2:
            raise ValueError("Only two-dimensional TXUV mesh maps support live updates")
        name = src.name()
        key = kind, name
        corner = kind == b"VMAD"
        if not name or key in self.maps or (corner and self.faces is None):
            raise ValueError("Invalid or duplicate LWO3 UV map")
        entries = {}
        while not src.done():
            point = src.index()
            if point >= len(self.points):
                raise ValueError("UV map points outside the live mesh")
            index = point
            if corner:
                face = src.index()
                if face >= len(self.faces) or point not in self.faces[face]:
                    raise ValueError("UV seam points outside its face")
                index = point, face
            if index in entries:
                raise ValueError("Duplicate LWO3 UV entry")
            entries[index] = src.floats(2)
        self.maps[key] = entries
        self.map_chunks[key] = raw
        if attrs is not None:
            self.map_attrs[key] = attrs

    def _read(self, data):
        forms = list(_chunks(data))
        if len(forms) != 1 or forms[0][0] != b"FORM" or forms[0][1][:4] != b"LWO3":
            raise ValueError("Choose a complete LWO3 object")
        self.chunks = list(_chunks(forms[0][1][4:]))
        seen = set()
        attrs = None
        for kind, body, raw in self.chunks:
            if attrs is not None and kind not in (b"VMAP", b"VMAD"):
                raise ValueError("Orphaned LWO3 map attributes")
            if kind in (b"LAYR", b"PNTS", b"POLS", b"BBOX", b"PTAG", b"TAGS", b"OTAG"):
                if kind in seen:
                    raise ValueError("Only a single-layer prop with one polygon type supports "
                                     "live updates (duplicate %r)" % kind)
                seen.add(kind)
            if kind in _MESH and self.layer is None:
                raise ValueError("LWO3 mesh data is missing a layer")
            if kind == b"TAGS":
                src = _Reader(body)
                self.tags = []
                while not src.done():
                    self.tags.append(src.name())
            elif kind == b"LAYR":
                src = _Reader(body)
                number, flags = src.word(), src.word()
                pivot, name = src.floats(3), src.name()
                if flags or not src.done():
                    raise ValueError("Hidden, flagged or parented object layers block live updates")
                self.layer = number, pivot, name
            elif kind == b"PNTS":
                if not body or len(body) % 12:
                    raise ValueError("Invalid LWO3 point data")
                src = _Reader(body)
                self.points = [src.floats(3) for _ in range(len(body) // 12)]
                self.mesh_records[kind] = raw
            elif kind == b"POLS" and self.points:
                self.polygon_type, self.faces = _faces(body, len(self.points))
                self.mesh_records[kind] = raw
            elif kind == b"BBOX" and self.points and len(body) == 24:
                self.bounds = _Reader(body).floats(6)
                self.mesh_records[kind] = raw
            elif kind == b"PTAG" and self.faces and self.tags:
                self.assignments = _assignments(body, self.faces, self.tags)
            elif kind == b"VMPA" and len(body) == 8:
                attrs = body
            elif kind in (b"VMAP", b"VMAD") and self.points:
                self._read_map(kind, body, raw, attrs)
                attrs = None
            elif kind == b"OTAG":
                src = _Reader(body)
                if src.take(4) != b"TXUV":
                    raise ValueError("Unsupported native LWO3 object tag")
                self.active_uv = src.name()
                if not self.active_uv or not src.done():
                    raise ValueError("Invalid active UV map")
            elif kind in _OBJECT_METADATA:
                self.metadata.append(raw)
            elif kind == b"FORM" and body[:4] == b"SURF":
                name = _surface(body[4:])
                if name in self.surfaces:
                    raise ValueError("Duplicate LWO3 surface name")
                self.surfaces[name] = body
            elif kind == b"FORM" and body[:4] == b"CLIP":
                _check_form(body)
                self.clips.append(body)
            else:
                raise ValueError("Unsupported live prop chunk %r" % (kind,))
        if attrs is not None or self.assignments is None:
            raise ValueError("Incomplete LWO3 mesh")
        if not self.tags or len(set(self.tags)) != len(self.tags):
            raise ValueError("Invalid LWO3 surface tag table")
        if set(self.tags) - set(self.surfaces):
            raise ValueError("A LWO3 surface tag has no matching surface")
        if self.active_uv is not None and self.active_uv not in self.map_names():
            raise ValueError("The active UV map is missing")
        if len(self.tags) > 65536:
            raise ValueError("Too many LWO3 surface tags")

    def map_names(self):
        return set(name for _, name in self.maps)


def _load(data, role):
    try:
        return _Prop(data)
    except (ValueError, struct.error) as error:
        raise ValueError("%s: %s" % (role, error))


def _compare_mesh(expected, actual, context):
    for name, attribute in (("layer name, index or pivot", "layer"),
                            ("point positions or order", "points"),
                            ("polygon type", "polygon_type"),
                            ("polygon topology or winding", "faces"),
                            ("face surface assignments", "assignments"),
                            ("UV maps or per-corner seams", "maps")):
        if getattr(expected, attribute) != getattr(actual, attribute):
            raise ValueError("%s: %s changed" % (context, name))


def _map_attributes(prop, key):
    # A new seam inherits the attributes of the corresponding continuous map.
    if key in prop.maps:
        return prop.map_attrs.get(key)
    return prop.map_attrs.get((b"VMAP", key[1]))


def _map_records(prop, staged, kind):
    # Keep the source order, including which map comes first in the live file.
    keys = [key for key in prop.map_chunks if key[0] == kind and key in staged.maps]
    keys.extend(key for key in staged.map_chunks if key[0] == kind and key not in prop.maps)
    for key in keys:
        attrs = _map_attributes(prop, key)
        if attrs is not None:
            yield _chunk(b"VMPA", attrs)
        yield staged.map_chunks[key]


def _merged_mesh(prop, staged, indices):
    yield staged.mesh_records[b"PNTS"]
    bounds = [bound(point[axis] for point in staged.points)
              for bound in (min, max) for axis in range(3)]
    yield _chunk(b"BBOX", struct.pack(">6f", *bounds))
    for record in _map_records(prop, staged, b"VMAP"):
        yield record
    yield staged.mesh_records[b"POLS"]
    for record in _map_records(prop, staged, b"VMAD"):
        yield record
    assignments = [_index(face) + struct.pack(">H", indices[name])
                   for face, name in sorted(staged.assignments.items())]
    yield _chunk(b"PTAG", b"SURF" + b"".join(assignments))


def merge(original, current, staged):
    """Return a replacement prop with staged mesh and current Layout shading."""
    original = _load(original, "Linked source")
    prop = _load(current, "Current Layout copy")
    staged = _load(staged, "Staged update")
    _compare_mesh(original, prop, "Layout mesh diverged from the linked source")
    if staged.layer != original.layer:
        raise ValueError("Staged update changed the layer name, index or pivot")
    if staged.map_names() != original.map_names():
        raise ValueError("Staged update added, removed or renamed a UV map")
    if set(staged.surfaces) - (set(prop.surfaces) & set(original.surfaces)):
        raise ValueError("Staged update uses a surface name absent from the linked source or Layout")
    for (kind, name), attrs in prop.map_attrs.items():
        if (kind, name) in staged.maps or attrs == _DEFAULT_MAP_ATTRIBUTES:
            continue
        remaining_kind = b"VMAD" if kind == b"VMAP" else b"VMAP"
        if attrs != _map_attributes(prop, (remaining_kind, name)):
            raise ValueError("Staged update would drop native UV map attributes")
    tags = prop.tags + sorted(set(staged.assignments.values()) - set(prop.tags))
    if len(tags) > 65536:
        raise ValueError("Staged update needs too many LWO3 surface tags")
    indices = dict((name, i) for i, name in enumerate(tags))
    records = []
    for kind, body, raw in prop.chunks:
        if kind == b"TAGS" and tags != prop.tags:
            records.append(_chunk(b"TAGS", b"".join(_name(name) for name in tags)))
        elif kind == b"PNTS":
            records.extend(_merged_mesh(prop, staged, indices))
        elif kind not in _MESH:
            records.append(raw)
    merged = _chunk(b"FORM", b"LWO3" + b"".join(records))
    result = _load(merged, "Merged replacement")
    _compare_mesh(staged, result, "Merged mesh verification failed")
    return merged


def verify_mesh(expected, actual):
    """Verify the layer, geometry, assignments and UVs of two snapshots."""
    expected = _load(expected, "Expected mesh")
    actual = _load(actual, "Layout mesh")
    _compare_mesh(expected, actual, "Layout mesh differs from the expected mesh")


def verify(expected, actual):
    """Verify a Layout readback against the expected replacement bytes."""
    expected = _load(expected, "Expected replacement")
    actual = _load(actual, "Layout readback")
    _compare_mesh(expected, actual, "Layout readback differs from the replacement")
    if expected.bounds != actual.bounds:
        raise ValueError("Layout readback changed the object bounds")
    if expected.surfaces != actual.surfaces:
        raise ValueError("Layout readback changed surface data, smoothing or nodes")
    if expected.clips != actual.clips:
        raise ValueError("Layout readback changed image clips")
    if expected.metadata != actual.metadata:
        raise ValueError("Layout readback changed object metadata")
    if expected.active_uv != actual.active_uv:
        raise ValueError("Layout readback changed the active UV map")
    for key in expected.maps:
        if expected.map_attrs.get(key, _DEFAULT_MAP_ATTRIBUTES) != actual.map_attrs.get(
                key, _DEFAULT_MAP_ATTRIBUTES):
            raise ValueError("Layout readback changed UV map attributes")
