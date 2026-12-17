"""Preview what a link will leave behind. No changes to the scene or files."""
from . import lwo3

# Export notes come from lwo_write/modern.rs, image.rs, image/color.rs,
# lwo_write.rs and lwo/lwo3/preserve.rs. Native materials need no archive.
_NATIVE = (": No archived LWO3 surface. Converted to static Principled values.",
           ": No archived LWO3 surface. Converted to a new Principled material with a UV image.")
_CONVERT = " Original network and unsupported inputs omitted"
_LOSS = ("omitted from conversion", "approximated with a constant",
         "RGB-only layer approximated with Image Color",
         "procedural or layered values written as their average",
         "one picture drives colour and data inputs")
_LABELS = {b"TXUV": "UV", b"WGHT": "weight", b"MORF": "relative morph",
           b"SPOT": "absolute morph", b"RGB ": "color", b"RGBA": "color",
           b"NORM": "normal"}


def material_losses(notes):
    """Call on Check and Create. Refuse only a send that replaces materials."""
    out = []
    for note in notes:
        note = note.strip()
        if note.endswith(_CONVERT):
            if not note[:-len(_CONVERT)].endswith(_NATIVE):
                out.append(note)
        elif (("unsupported" in note.lower() and "No archived LWO3 surface" not in note)
              or any(reason in note for reason in _LOSS)
              or note.startswith(("Conflicting colour spaces for ",
                                  "Each LWO3 material uses the first item with that tag."))):
            out.append(note)
    return out


def crease_notes(host, ids):
    """Creases have no LWO3 output. Even the initial link needs this warning."""
    out = []
    for layer, item in enumerate(ids, 1):
        if host.mesh_get(item, data=True).get("creases"):
            out.append("Layer %d — edge creases stay in Operandi. Check the silhouette." % layer)
    return out


def _extras(obj):
    """Color and normal records lack transfer channels. Resolve part tags by
    name so reordering TAGS alone is quiet. Never infer which side changed."""
    extra = {}
    layer, group = None, 0
    for c in obj.chunks:
        kind = c.data[:4]
        if c.id == b"LAYR":
            layer, group = lwo3.Reader(c.data).word(), 0
        elif c.id == b"POLS":
            group += 1
        elif c.id in (b"VMAP", b"VMAD") and kind in (b"RGB ", b"RGBA", b"NORM"):
            name = c.data[6:c.data.index(b"\0", 6)]
            records = extra.setdefault((layer, _LABELS[kind], name), [])
            records.append((group if c.id == b"VMAD" else None, c.data))
        elif c.id == b"PTAG" and kind == b"PART":
            parts = extra.setdefault((layer, "part tags", b""), {})
            src = lwo3.Reader(c.data)
            src.take(4)
            while not src.empty():
                face = src.vx()
                parts[group, face] = obj.tags[src.word()]
    return extra


def _label(layer, label, name):
    suffix = " '%s'" % name.decode("utf-8", "replace") if name else ""
    return "Layer %d — %s%s" % (layer + 1, label, suffix)


def differences(local, remote):
    """Pass the parsed lwo3.Object of the export and the saved Layout file.
    The link already reports changed channels, so show individual map names
    without treating ordinary value edits as incompatible."""
    notes = []
    for key in sorted(local.maps.keys() | remote.maps.keys()):
        layer, kind, name = key
        if local.maps.get(key) == remote.maps.get(key):
            continue
        label = _label(layer, _LABELS[kind], name)
        if key in local.maps and key in remote.maps:
            notes.append(label + " values differ.")
        else:
            side = "Operandi" if key in local.maps else "Layout"
            channel = lwo3.MAP_TYPES[kind][0]
            notes.append("%s exists only in %s. Match map names and types to transfer %s."
                         % (label, side, channel))
    try:
        here, there = _extras(local), _extras(remote)
    except (IndexError, ValueError, lwo3.LinkError):
        notes.append("Could not compare color, normal or part records. These stay in Layout.")
        return notes
    for key in sorted(here.keys() | there.keys()):
        if here.get(key) != there.get(key):
            notes.append(_label(*key) + " records differ. The link keeps the Layout version.")
    return notes
