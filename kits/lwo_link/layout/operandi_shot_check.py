"""Verify temporary LWSC 8 copies for one live replacement. Python 2.7 and 3."""
import os
import re
from decimal import Decimal, DecimalException

try:
    integer_types = (int, long)
    text_type = unicode
except NameError:
    integer_types = (int,)
    text_type = str

FALLBACK = "Use Send to New Revision for this shot."
ITEM_ID = re.compile(br"1[0-9a-fA-F]{7}\Z")
LAYER_LIMIT = 65536  # One-based, from the LWO u16 layer index.
NUMERIC_TOLERANCE = Decimal("1e-12")  # SaveSceneCopy can round envelope tangents.
NUMBER = re.compile(br"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
DISPLACEMENTS = (b"_NodalDisplacement", b"_SurfaceDisplacement", b"_DisplacementMap")
ITEM_BOUNDARIES = (b"LoadObjectLayer", b"AddNullObject", b"AddLight", b"AddCamera")
CROSS_OBJECT_EFFECTS = (b"instance", b"bullet", b"dynamics")


def _refuse(message):
    raise ValueError("%s. %s" % (message, FALLBACK))


def _text(value):
    try:
        return value if isinstance(value, text_type) else value.decode("utf-8")
    except (AttributeError, UnicodeError):
        _refuse("Use a local UTF-8 object path")


def _target_id(value):
    if isinstance(value, integer_types):
        value = "%08x" % value
    try:
        identity = _text(value).encode("ascii").lower()
    except UnicodeError:
        _refuse("Reconnect the link to a Layout object with an explicit item ID")
    if not ITEM_ID.match(identity):
        _refuse("Reconnect the link to a Layout object with an explicit item ID")
    return identity


def _safe_path(value):
    value = _text(value)
    suffix = value[2:] if os.name == "nt" and value[1:2] == ":" else value
    if (not value.lower().endswith(".lwo") or value != value.strip()
            or value.startswith(("//", "\\\\")) or ":" in suffix or '"' in suffix
            or ".." in re.split(r"[/\\]", value)
            or (os.name != "nt" and "\\" in value)
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        _refuse("Save object files at unambiguous local LWO paths")
    return value


def _win_file_key(path):
    # Python 2.7 on Windows does not expose the underlying volume and file ID
    # in stat(). Use the opened target's identity, including through junctions.
    import ctypes
    from ctypes import wintypes

    class FileIdInfo(ctypes.Structure):
        _fields_ = [("volume", ctypes.c_uint64), ("file_id", ctypes.c_ubyte * 16)]

    share_read_write_delete = 7
    open_existing = 3
    file_id_info = 18
    invalid_handle = ctypes.c_void_p(-1).value
    kernel = ctypes.WinDLL("kernel32")
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    query.restype = wintypes.BOOL
    final_path = kernel.GetFinalPathNameByHandleW
    final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    final_path.restype = wintypes.DWORD
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = create(path, 0, share_read_write_delete, None, open_existing, 0, None)
    if handle is None or handle == invalid_handle:
        _refuse("Cannot open the referenced object for file identity checks")
    try:
        # A final DOS drive path checks that namespace aliases resolved locally.
        needed = final_path(handle, None, 0, 0)
        if not needed:
            _refuse("Cannot resolve the Windows object path")
        resolved = ctypes.create_unicode_buffer(needed)
        length = final_path(handle, resolved, needed, 0)
        if (not 0 < length < needed
                or not re.match(r"^\\\\\?\\[A-Za-z]:\\", resolved.value)):
            _refuse("Use an object file on a local Windows volume")
        info = FileIdInfo()
        if not query(handle, file_id_info, ctypes.byref(info), ctypes.sizeof(info)) or not any(info.file_id):
            _refuse("Use a Windows filesystem that can verify object file identity")
        return info.volume, tuple(info.file_id)
    finally:
        close(handle)


def _file_key(path):
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        _refuse("Save or locate each object file referenced by the open shot")
    if not os.path.isfile(path):
        _refuse("Save or locate each object file referenced by the open shot")
    if os.name == "nt":
        return _win_file_key(path)
    if not info.st_ino:
        _refuse("Use a local filesystem that can verify object file identity")
    return info.st_dev, info.st_ino


def _absolute(path):
    path = _safe_path(path)
    if not os.path.isabs(path) or (os.name == "nt" and not os.path.splitdrive(path)[0]):
        _refuse("Reconnect using the object's full path")
    return path


def _resolve(raw, directory):
    raw = _text(raw)
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    if raw.startswith(":"):
        raw = "/" + raw[1:]
    path = _safe_path(raw)
    if os.path.isabs(path):
        return _file_key(_absolute(path))
    if os.path.splitdrive(path)[0] or (os.name == "nt" and path.startswith(("/", "\\"))):
        _refuse("Reconnect using the object's full path")
    beside = os.path.join(directory, path)
    content = os.path.join(os.path.dirname(directory), path)
    if os.path.isfile(content):
        content_key = _file_key(content)
        if os.path.isfile(beside) and _file_key(beside) != content_key:
            _refuse("Move the duplicate object file out of the scene or content folder")
        return content_key
    return _file_key(beside)


class Scene(object):
    def __init__(self):
        self.objects = []
        self.references = {}
        self.current = None
        self.keys = set()


class Load(object):
    def __init__(self, layer, path, start):
        self.layer = layer
        self.path = path
        self.start = start
        self.end = start + len(path)


def _fields(line):
    words = line.split(None, 1)
    return (words[0], words[1] if len(words) == 2 else b"") if words else (b"", b"")


def _check_plugin(header, body, disabled, owner, target):
    if any(effect in header.lower() for effect in CROSS_OBJECT_EFFECTS):
        _refuse("The shot uses instancing or dynamics")
    fields = header.split(None, 3)
    if len(fields) != 4:
        _refuse("Save a current-format Layout scene with valid plug-in records")
    kind, name = fields[1], fields[3]
    if kind == b"MasterHandler":
        _refuse("Remove scene Master plug-ins before a live replacement")
    if kind == b"MeshDeformerHandler":
        if name == b"_Bones" and not body:
            return
        if name == b"_Morphing" and (owner != target or disabled):
            return
        if disabled and name in DISPLACEMENTS:
            return
        _refuse("Disable the unsupported mesh deformation before a live replacement")
    if kind == b"MeshModifierHandler" and name == b"_Subdivision" and not body:
        return
    if kind == b"PrimitiveHandler" and name == b"MeshPrimitive" and not body:
        return
    if kind in (b"ChannelHandler", b"ItemMotionHandler", b"ObjectReplacementHandler"):
        _refuse("A motion or channel plug-in may refer to the original object name")
    if owner == target or kind in (b"MeshModifierHandler", b"PrimitiveHandler"):
        _refuse("Disable the unsupported mesh plug-in before a live replacement")


def _register(scene, command, value, end):
    layer = None
    if command == b"LoadObjectLayer":
        word, value = _fields(value)
        if (not word.isdigit() or len(word) > len(str(LAYER_LIMIT))
                or not 1 <= int(word) <= LAYER_LIMIT):
            _refuse("Save the shot with explicit Layout object layers")
        layer = int(word)
    identity, path = _fields(value)
    identity = identity.lower()
    if not ITEM_ID.match(identity) or not path or identity in scene.objects:
        _refuse("Save the shot with unique, explicit Layout object IDs")
    scene.objects.append(identity)
    if layer is not None:
        scene.references[identity] = Load(layer, path, end - len(path))
    return identity


def _read(raw, target):
    if not isinstance(raw, bytes) or re.search(br"[\x00-\x08\x0b\x0c\x0e-\x1f]|\r(?!\n)", raw):
        _refuse("Save a current-format Layout scene copy")
    rows = raw.split(b"\n")
    if [row.strip() for row in rows[:2]] != [b"LWSC", b"8"]:
        _refuse("Save a current-format Layout 2025 scene copy")
    scene = Scene()
    depth, envelope, owner, plugin, current = 0, None, None, None, None
    offset = len(rows[0]) + len(rows[1]) + 2
    for index, row in enumerate(rows[2:], 2):
        line = row.strip()
        end = offset + len(row.rstrip())
        offset += len(row) + 1
        command, value = _fields(line)
        # A different object's morph can depend on this mesh. This reference
        # can occur outside the standard morph handler in an unsaved shot.
        if command == b"MorphTarget" and value not in (b"0", b"00000000"):
            if value.lower() == target or owner == target:
                _refuse("The linked object participates in a Layout morph")
            if not ITEM_ID.match(value):
                _refuse("Cannot identify a Layout morph target")
        if plugin is not None:
            if command == b"EndPlugin":
                header, body = plugin
                next_row = index + 1
                while next_row < len(rows) and not rows[next_row].strip():
                    next_row += 1
                disabled = rows[next_row].strip() if next_row < len(rows) else b""
                _check_plugin(header, body, disabled == b"PluginEnabled 0", owner, target)
                plugin = None
            elif line:
                plugin[1].append(line)
            continue
        if command == b"{" and value == b"GE_Expression_Lib":
            # Layout derives the item name from its file. A named expression
            # can silently stop working when the model path changes.
            if [r.strip() for r in rows[index + 1:index + 3]] != [b"1", b"}"]:
                _refuse("Layout expressions may refer to the original object name")
        if command == b"{":
            depth += 1
            if value == b"Envelope":
                envelope = depth
        elif command == b"}":
            if depth == envelope:
                envelope = None
            depth -= 1
            if depth < 0:
                _refuse("Save a Layout scene with balanced attribute blocks")
        elif depth == envelope and command == b"Key":
            scene.keys.add(index)
        elif depth == 0 and command == b"Plugin":
            plugin = (line, [])
        elif depth == 0:
            if command == b"EndPlugin":
                _refuse("Save a Layout scene with balanced plug-in records")
            if command in ITEM_BOUNDARIES:
                owner = (_register(scene, command, value, end)
                         if command in ITEM_BOUNDARIES[:2] else None)
            elif command.startswith(b"LoadObject") or command == b"AddObject":
                _refuse("Save the shot with explicit Layout object layers")
            elif command == b"CurrentObject":
                if current is not None or not value.isdigit() or len(value) > len(str(len(rows))):
                    _refuse("Cannot verify the previous Layout object selection")
                current = int(value)
            elif owner == target and command in (b"AddBone", b"BoneName", b"BoneWeightMapName"):
                _refuse("The linked object has a Layout skeleton")
            elif command == b"UseBonesFrom":
                word, _ = _fields(value)
                if owner == target or word.lower() == target or word != b"0" and not ITEM_ID.match(word):
                    _refuse("Cannot rule out a shared Layout skeleton")
            # Layout writes these global lighting options after the last
            # mesh in a shot even when that mesh has no point cache.
            elif command in (b"RadiosityCacheModulus", b"RadiosityCacheFilePath"):
                continue
            elif owner == target and (command in (b"DisplacementPlugin", b"ObjectReplacement")
                                     or b"cache" in command.lower() or b"mdd" in command.lower()):
                _refuse("Remove the linked object's point cache or object replacement")
            elif command != b"RenderInstances" and any(
                effect in command.lower() for effect in CROSS_OBJECT_EFFECTS
            ):
                _refuse("The shot uses instancing or dynamics")
    if depth or plugin is not None:
        _refuse("Save a Layout scene with complete attribute and plug-in blocks")
    if current is not None:
        if current >= len(scene.objects):
            _refuse("Cannot verify the previous Layout object selection")
        scene.current = str(scene.objects[current].decode("ascii"))
    return scene


def _checked(raw, directory, target_id, expected_object_path):
    directory = _text(directory)
    if not os.path.isabs(directory) or not os.path.isdir(directory):
        _refuse("Keep the scene copies beside the open shot")
    directory = os.path.normpath(directory)
    target = _target_id(target_id)
    expected = _file_key(_absolute(expected_object_path))
    scene = _read(raw, target)
    uses = [identity for identity, load in scene.references.items()
            if _resolve(load.path, directory) == expected]
    if uses != [target] or scene.references[target].layer != 1:
        _refuse("Reconnect a single use of layer 1 on the linked object")
    return scene, scene.references[target]


def check_scene(raw_bytes, directory, target_id, expected_object_path):
    """Verify the linked prop and return the hidden CurrentObject item ID."""
    return _checked(raw_bytes, directory, target_id, expected_object_path)[0].current


def _same_key(before, after):
    a, b = before.split(), after.split()
    if len(a) != len(b) or len(a) != 10 or a[0] != b"Key" or b[0] != b"Key" or a[1:7] != b[1:7]:
        return False
    try:
        return all(NUMBER.match(x) and NUMBER.match(y)
                   and abs(Decimal(x.decode("ascii")) - Decimal(y.decode("ascii"))) <= NUMERIC_TOLERANCE
                   for x, y in zip(a[7:], b[7:]))
    except DecimalException:
        return False


def _patch(raw, load, replacement):
    return raw[:load.start] + replacement + raw[load.end:]


def compare_scenes(before, after, directory, target_id, old_object, new_object):
    """Require the target path to change, preserving every other saved field."""
    if _file_key(_absolute(old_object)) == _file_key(_absolute(new_object)):
        _refuse("The revision must have its own object file")
    old_scene, previous = _checked(before, directory, target_id, old_object)
    new_scene, current = _checked(after, directory, target_id, new_object)
    restored = _patch(after, current, previous.path)
    if before == restored:
        return
    first, second = before.split(b"\n"), restored.split(b"\n")
    if len(first) != len(second):
        _refuse("Layout changed other shot data during replacement")
    keys = old_scene.keys & new_scene.keys
    for index, (a, b) in enumerate(zip(first, second)):
        if a != b and (index not in keys or not _same_key(a, b)):
            _refuse("Layout changed other shot data on scene line %d" % (index + 1))


def repoint(before, directory, target_id, old_object, new_object):
    """Return a recovery scene referencing an existing sibling object copy."""
    old, new = _absolute(old_object), _absolute(new_object)
    if (os.path.realpath(os.path.dirname(old)) != os.path.realpath(os.path.dirname(new))
            or _file_key(old) == _file_key(new)):
        _refuse("Keep the separate recovery object beside the linked object")
    _, load = _checked(before, directory, target_id, old)
    replacement = new.replace(os.sep, "/").encode("utf-8")
    path = load.path.strip(b'"')
    if path.startswith(b":") and replacement.startswith(b"/"):
        replacement = b":" + replacement[1:]
    if load.path.startswith(b'"'):
        replacement = b'"' + replacement + b'"'
    staged = _patch(before, load, replacement)
    _checked(staged, directory, target_id, new)
    return staged
