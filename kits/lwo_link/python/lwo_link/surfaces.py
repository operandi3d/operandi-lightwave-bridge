"""Fingerprints of the surfaces an LWO3 object's polygons use.

Compares the node graph and smoothing angle of each assigned surface, and
the clip table. Layout adds preview chunks and expands default Principled
attributes on its first save, so those are left out of the comparison.

Moving material edits between files (send or receive) is not part of this
kit yet: that needs Operandi's LWO3 node-graph checks, which live in its
LWO3 format code. Status still reports material changes and conflicts.
"""
import hashlib
import struct

INVALID = "Invalid or unsupported linked LWO3 object"


def _digest(data):
    return hashlib.sha256(bytes(data)).hexdigest()


def _put(out, data):
    out += struct.pack(">Q", len(data))
    out += data


def _string(data):
    end = data.find(b"\0")
    if end < 0:
        raise ValueError(INVALID)
    return data[:end]


def _read(data):
    from .lwo3 import read
    return read(data)


def _field(fields, id):
    found = [f for f in fields if f.id == id]
    if len(found) != 1:
        raise ValueError(INVALID)
    return found[0].data


def _nested(data, id):
    for f in _read(data):
        if f.id == b"FORM" and f.data.startswith(id):
            return f.data[4:]
    raise ValueError(INVALID)


class Surfaces(object):
    def __init__(self):
        self.used = set()      # surface names polygons are tagged with
        self.table = {}        # name -> (chunk index, fields)
        self.clips = []
        self.dependent = False  # a surface based on another, or unknown FORMs

    def add(self, index, chunk):
        if chunk.data.startswith(b"CLIP"):
            self.clips.append(chunk.raw)
        elif chunk.data.startswith(b"SURF"):
            from .lwo3 import LinkError, Reader
            fields = _read(chunk.data[4:])
            src = Reader(_field_or_error(fields, b"    "))
            name = src.string()
            if not name or name in self.table:
                raise LinkError(INVALID)
            self.table[name] = (index, fields)
            if src.string() or not src.empty():
                self.dependent = True
        else:
            self.dependent = True

    def fingerprint(self):
        out = bytearray()
        for clip in self.clips:
            _put(out, clip)
        for name in sorted(self.used):
            _put(out, name)
            entry = self.table.get(name)
            if entry is None:
                continue
            for f in entry[1]:
                if f.id == b"SMAN":
                    _put(out, f.raw)
                if f.id == b"FORM" and f.data.startswith(b"NODS"):
                    nodes = f.data[4:]
                    try:
                        graph = canonical(nodes)
                    except Exception:
                        graph = nodes
                    _put(out, graph)
        return _digest(out)

    def update(self, source):
        from .lwo3 import LinkError
        raise LinkError("Material transfers are not in this version of the kit. "
                        "Send or receive the other channels")


def _field_or_error(fields, id):
    from .lwo3 import LinkError
    try:
        return _field(fields, id)
    except ValueError:
        raise LinkError(INVALID)


def canonical(graph):
    out = bytearray()
    principled = False
    for f in _read(_nested(graph, b"NNDS")):
        if f.id == b"NSRV":
            principled = _string(f.data) == b"Principled BSDF"
            _put(out, f.data)
        else:
            if not f.data.startswith(b"NTAG"):
                raise ValueError(INVALID)
            node = f.data[4:]
            fields = _read(node)
            for id in (b"NNME", b"NRNM", b"NCRD", b"NMOD"):
                _put(out, _field(fields, id))
            data = _nested(node, b"NDTA")
            _put(out, _attributes(data) if principled else data)
    _put(out, _nested(graph, b"NCON"))
    return bytes(out)


def _attributes(data):
    attrs = {}
    entries = _nested(_nested(_nested(data, b"ATTR"), b"META"), b"ADAT")
    for f in _read(entries):
        if not f.data.startswith(b"ENTR"):
            raise ValueError(INVALID)
        entry = f.data[4:]
        name = _string(_field(_read(entry), b"NAME"))
        value = _nested(entry, b"VALU")
        if not _default_value(name, value):
            attrs[name] = value
    out = bytearray()
    for name in sorted(attrs):
        _put(out, name)
        _put(out, attrs[name])
    return bytes(out)


# Attributes Layout 2025.0.5 adds to a new Principled material, with the
# values it gives them (measured by the PR 1509 Layout test).
_DEFAULTS = {}
for _n in (b"Sheen", b"Sheen Tint", b"Specular Tint", b"Translucency", b"Flatness",
           b"Subsurface", b"Asymmetry", b"Anisotropic", b"Rotation", b"Clearcoat"):
    _DEFAULTS[_n] = (0.0,)
for _n in (b"Clearcoat Gloss", b"Transmittance Distance", b"Bump Height"):
    _DEFAULTS[_n] = (1.0,)
_DEFAULTS[b"Subsurface Scattering"] = (1.0, 1.0, 1.0)
_DEFAULTS[b"Distance"] = (0.1,)
_DEFAULTS[b"Transmittance"] = (0.502, 0.502, 0.502)


def _default_value(name, value):
    if name == b"Thin":
        return value == b"    \0\0\0\x08int\0\0\0\0\0"
    expected = _DEFAULTS.get(name)
    if expected is None:
        return False
    try:
        v = _field(_read(_nested(value, b"VALU")), b"    ")
    except Exception:
        return False
    return len(v) == 4 + 8 * len(expected) and all(
        v[4 + 8 * i:12 + 8 * i] == struct.pack(">d", e) for i, e in enumerate(expected))
