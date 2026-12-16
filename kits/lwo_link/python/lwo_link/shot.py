"""Stage a Layout 2025 shot without rewriting its animation, rig or
plug-in state: only the file names of top-level object loads change.
The caller writes the copy next to the original so relative paths still
resolve."""
import os
import re

from .lwo3 import LinkError

MALFORMED = "Expected a saved Layout 2025 scene with explicit object IDs"
BAD_PATH = "Unsafe or ambiguous object path in Layout scene"
# LAYR uses zero-based 16-bit indices, LoadObjectLayer starts at one.
MAX_LAYER = 0xffff + 1
WINDOWS = os.name == "nt"


class Reference(object):
    def __init__(self, key, start, end, path, mac):
        self.key, self.start, self.end, self.path, self.mac = key, start, end, path, mac


def targets(scene, old, scene_dir):
    """The "<item id>:<layer>" keys of every load of `old` in the shot."""
    return sorted(r.key for r in _select(scene, old, scene_dir, None))


def stage(scene, old, new, scene_dir):
    """The shot with every load of `old` pointing at `new` instead."""
    name = _absolute_object(new).replace("\\", "/")
    out = bytearray()
    start = 0
    for ref in _select(scene, old, scene_dir, new):
        out += scene[start:ref.start]
        if ref.mac and name.startswith("/"):
            out += b":" + name[1:].encode("utf-8")
        else:
            out += name.encode("utf-8")
        start = ref.end
    out += scene[start:]
    return bytes(out)


def _has_parent_dir(path):
    return ".." in re.split(r"[\\/]", path)


def _absolute_object(path):
    path = str(path)
    if not os.path.isabs(path) or not path.lower().endswith(".lwo") \
            or _has_parent_dir(path) or not _safe(path):
        raise LinkError(BAD_PATH)
    return path


def _safe(name):
    suffix = name[2:] if WINDOWS and name[1:2] == ":" else name
    return (bool(name) and name.strip() == name
            and not name.startswith("//") and not name.startswith("\\\\")
            and (WINDOWS or "\\" not in name)
            and '"' not in suffix and ":" not in suffix
            and not any(ord(c) < 32 or ord(c) == 127 for c in name))


def _same(a, b):
    if a == b:
        return True
    try:
        return os.path.realpath(a) == os.path.realpath(b) and os.path.exists(a) and os.path.exists(b)
    except OSError:
        return False


def _token(rest):
    parts = rest.split(None, 1)
    if not parts:
        return b"", b""
    return parts[0], parts[1].lstrip() if len(parts) > 1 else b""


def _item_id(word, ids):
    try:
        text = word.decode("ascii")
    except UnicodeDecodeError:
        raise LinkError(MALFORMED)
    if len(text) != 8 or not text.startswith("1") or not re.match(r"^[0-9a-fA-F]{8}$", text):
        raise LinkError(MALFORMED)
    id = int(text, 16)
    if id in ids:
        raise LinkError("Duplicate Layout object ID")
    ids.add(id)
    return id


def _select(scene, old, dir, new):
    old, dir = str(old), str(dir)
    _absolute_object(old)
    if not os.path.isfile(old) or not os.path.isabs(dir) or not os.path.isdir(dir):
        raise LinkError("Missing linked Layout object or scene directory")
    # Only LF and CRLF line ends: a stray CR or NUL could hide a load.
    if b"\0" in scene or re.search(b"\r(?!\n)", scene):
        raise LinkError(MALFORMED)
    lines = scene.splitlines(True)
    if len(lines) < 2 or lines[0].strip() != b"LWSC" or lines[1].strip() != b"8":
        raise LinkError(MALFORMED)
    depth, plugin = 0, False
    ids, selected = set(), []
    offset = len(lines[0]) + len(lines[1])
    for line in lines[2:]:
        line_start = offset
        offset += len(line)
        text = line.strip()
        command, rest = _token(text)
        # Only top-level lines, outside { } blocks and Plugin sections.
        if plugin:
            if command == b"EndPlugin":
                plugin = False
            continue
        if command == b"{":
            depth += 1
            continue
        if command == b"}":
            if depth == 0:
                raise LinkError(MALFORMED)
            depth -= 1
            continue
        if depth > 0:
            continue
        if command == b"Plugin":
            plugin = True
            continue
        if command == b"EndPlugin":
            raise LinkError(MALFORMED)
        if command == b"AddNullObject":
            word, rest = _token(rest)
            _item_id(word, ids)
        elif command == b"LoadObjectLayer":
            word, rest = _token(rest)
            if not word.isdigit() or not 1 <= int(word) <= MAX_LAYER:
                raise LinkError(MALFORMED)
            layer = int(word)
            word, rest = _token(rest)
            id = _item_id(word, ids)
            # rest is a slice of the stripped line: find where it starts.
            rest_at = line_start + line.index(text) + (len(text) - len(rest))
            ref = _reference(dir, rest, rest_at, "%08x:%d" % (id, layer))
            if new is not None and _same(str(new), ref.path):
                raise LinkError("Layout already references the proposed destination")
            if _same(old, ref.path):
                selected.append(ref)
        elif command.startswith(b"LoadObject"):
            raise LinkError(MALFORMED)
    if plugin or depth != 0:
        raise LinkError(MALFORMED)
    if not selected:
        raise LinkError("Layout scene does not reference this object")
    return selected


def _reference(dir, rest, at, key):
    try:
        raw = rest.decode("utf-8")
    except UnicodeDecodeError:
        raise LinkError(BAD_PATH)
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
        at += 1
    raw_bytes = raw.encode("utf-8")
    mac = raw.startswith(":")
    name = raw.replace(":", "/", 1) if mac else raw
    if not _safe(name) or _has_parent_dir(name):
        raise LinkError(BAD_PATH)
    path = name
    if not os.path.isabs(path):
        # Layout searches the scene folder and the content folder above it.
        # Never decide which file it is from the base name alone.
        if WINDOWS and (path[1:2] == ":" or path.startswith(("\\", "/"))):
            raise LinkError(BAD_PATH)
        sibling = os.path.join(dir, path)
        content = os.path.join(os.path.dirname(dir), path)
        content = content if os.path.isfile(content) else None
        if os.path.isfile(sibling) and content and not _same(sibling, content):
            raise LinkError(BAD_PATH)
        path = content if (not os.path.isfile(sibling) and content) else sibling
    return Reference(key, at, at + len(raw_bytes), path, mac)
