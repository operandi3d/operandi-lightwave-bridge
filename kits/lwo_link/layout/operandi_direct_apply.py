"""Verified addition of one committed polygon prop on Layout's UI thread.

A LoadObject call has no trustworthy undo contract. Keep the original scene
and live object copies, and report uncertainty if anything cannot be proven.
"""
from __future__ import absolute_import
from collections import Counter
import math
import os
import re
import struct

import operandi_apply as apply
import operandi_direct_scene as source
import operandi_live_mesh as mesh
import operandi_shot_check as scenes
import operandi_wire as wire

_LOAD = re.compile(br"^(LoadObjectLayer\s+)([1-9][0-9]*)(\s+)(1[0-9a-fA-F]{7})(\s+)([^\r\n]+)(\r?\n)?$")
_ITEM = re.compile(br"^(LoadObjectLayer|AddNullObject|AddBone|AddCamera|AddLight)\s+")
_ID = re.compile(br"^[1-4][0-9a-fA-F]{7}$")

# Fingerprint of our generated, untouched Layout 2025.0.5 ClearScene fixture
# (tests/fixtures/native-default-layout-2025.0.5.lws). Only environment paths
# and viewport dimensions, and the observed new-scene frame-rate and
# navigation preferences are canonicalized, never camera/light fields.
_DEFAULT_SCENE_SHA = "d2463b5f1cfe77990ef0b14ed70be74a77887e7e10e9c95627d8fc77728527e2"
_DEFAULT_POSES = {
    "20000000": ((-2., 2., -2.), (math.pi / 4., math.radians(35.), 0.), (1., 1., 1.), (0., 0., 0.)),
    "20000001": ((2., 0., 0.), (0., 0., 0.), (1., 1., 1.), (0., 0., 0.)),
    "30000000": ((0., 0., -5.), (0., 0., 0.), (1., 1., 1.), (0., 0., 0.)),
}
_DEFAULT_RENDER_SUFFIXES = {b"SaveRGBImagesPrefix": "/Renders/Final_Render_",
                            b"SaveAlphaImagesPrefix": "/Renders/Alpha_"}


def scene_name(lw):
    """Identify the current Layout document, including the unnamed document."""
    value = (lw.LWSceneInfo().filename or "").replace("\\", "/")
    if value.startswith(":"):
        value = "/" + value[1:]
    return os.path.realpath(value) if os.path.isabs(value) else value


class _UnverifiedContentDirectory(ValueError):
    """The SDK or serialized path cannot identify an existing local directory."""


def _content_path(value):
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeError:
            raise _UnverifiedContentDirectory("Cannot verify Layout's content directory")
    if not isinstance(value, type(u"")):
        raise _UnverifiedContentDirectory("Cannot verify Layout's content directory")
    value = value.replace("\\", "/")
    if value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    if value.startswith(":"):
        value = "/" + value[1:]
    if (not os.path.isabs(value) or value.startswith("//") or '"' in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise _UnverifiedContentDirectory("Cannot verify Layout's content directory")
    directory = os.path.normcase(os.path.realpath(value))
    if not os.path.isdir(directory):
        raise _UnverifiedContentDirectory("Layout's content directory does not exist")
    return directory


def content_directory(lw):
    """Read Layout's current directory through the documented SDK global."""
    try:
        getter = lw.LWDirInfoFunc
        key = getattr(lw, "LWFTYPE_CONTENT", "Content")
        try:
            path = getter(key)
        except TypeError:
            path = getter()(key)
        return _content_path(path)
    except (AttributeError, TypeError, UnicodeError):
        raise _UnverifiedContentDirectory("Cannot verify Layout's content directory")


def objects(lw):
    info = lw.LWItemInfo()
    obj = info.first(lw.LWI_OBJECT, None)
    result = {}
    while obj:
        key = "%08x" % int(obj)
        raw = lw.LWObjectInfo().filename(obj)
        result[key] = apply.source(raw, ".lwo") if raw else None
        obj = info.next(obj)
    return result


def pose_samples(lw, identities=None):
    """Evaluate old motion before serialization so Layout settles its tangents."""
    info, scene = lw.LWItemInfo(), lw.LWSceneInfo()
    fps = scene.framesPerSecond
    if fps <= 0 or math.isnan(fps) or math.isinf(fps):
        raise ValueError("Cannot verify the Layout scene frame rate")
    first, end = scene.frameStart / float(fps), scene.frameEnd / float(fps)
    times = sorted(set([first, end, lw.LWInterfaceInfo().curTime] +
                       [first + (end - first) * fraction / 4.0 for fraction in (1, 2, 3)]))
    items = []
    for kind in (lw.LWI_OBJECT, lw.LWI_LIGHT, lw.LWI_CAMERA):
        item = info.first(kind, None)
        while item:
            items.append(item)
            if kind == lw.LWI_OBJECT:
                bone = info.first(lw.LWI_BONE, item)
                while bone:
                    items.append(bone)
                    bone = info.next(bone)
            item = info.next(item)
    samples = {}
    for item in items:
        key = "%08x" % int(item)
        if identities is None or key in identities:
            samples[key] = [tuple(info.param(item, parameter, time)) for time in times
                            for parameter in (lw.LWIP_W_POSITION, lw.LWIP_ROTATION_ITEM,
                                              lw.LWIP_SCALING, lw.LWIP_PIVOT)]
    if identities is not None and set(samples) != set(identities):
        raise ValueError("Existing Layout pose identities changed")
    return samples


def _absolute_model_path(path, expected):
    text = path.strip().decode("utf-8")
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    text = text.replace("\\", "/")
    if text.startswith(":"):
        text = "/" + text[1:]
    if os.path.isabs(text):
        valid = apply.same(text, expected)
    else:
        valid = (not any(part in (".", "..", "") for part in text.split("/"))
                 and expected.replace("\\", "/").endswith("/" + text))
    if not valid:
        raise ValueError("Scene copy object path disagrees with the live Layout item")
    return expected.replace("\\", "/").encode("utf-8")


def _top_level(raw):
    """Yield top-level records and reject incomplete scene snapshots."""
    lines = raw.splitlines(True)
    if [line.strip() for line in lines[:2]] != [b"LWSC", b"8"]:
        raise ValueError("Expected a current-format Layout scene copy")
    depth, plugin = 0, False
    for index, line in enumerate(lines[2:], 2):
        words = line.strip().split(None, 1)
        command = words[0] if words else b""
        if plugin:
            if command == b"EndPlugin":
                plugin = False
        elif command == b"Plugin":
            plugin = True
        elif command == b"{":
            depth += 1
        elif command == b"}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unexpected closing scene attribute")
        elif not depth:
            yield index, line
    if depth or plugin:
        raise ValueError("Incomplete scene copy")


def normalize_snapshot(lw, raw):
    """Make only verified load paths absolute before moving a copy off-site."""
    live = objects(lw)
    files = dict((key, name) for key, name in live.items() if name)
    lines = raw.splitlines(True)
    seen = set()
    for index, line in _top_level(raw):
        if not line.startswith(b"LoadObject"):
            continue
        match = _LOAD.match(line)
        if not match:
            raise ValueError("Unsupported Layout object reference in scene copy")
        key = match.group(4).decode("ascii").lower()
        if key in seen or key not in files:
            raise ValueError("Scene copy does not match the live object IDs")
        seen.add(key)
        canonical = _absolute_model_path(match.group(6), files[key])
        # Keep the original line prefix and newline. The reference uses the
        # native Layout absolute POSIX spelling, including spaces.
        lines[index] = b"".join(match.group(i) for i in range(1, 6)) + canonical + (match.group(7) or b"")
    if seen != set(files):
        raise ValueError("The scene copy omits a live Layout object")
    return b"".join(lines)


def _items(raw):
    result = {}
    for index, line in _top_level(raw):
        if not _ITEM.match(line):
            continue
        fields = line.split(None, 3)
        key = fields[2] if fields[0] == b"LoadObjectLayer" else fields[1]
        key = key.lower()
        if not _ID.match(key) or key in result:
            raise ValueError("Invalid or repeated Layout item identity")
        result[key] = index
    return result


def _field(raw, name):
    values = [line.split(None, 1)[1].strip() for _, line in _top_level(raw)
              if line.split(None, 1)[:1] == [name]]
    if len(values) != 1:
        raise ValueError("Missing or ambiguous Layout " + name.decode("ascii"))
    return values[0]


def verified_grid(raw):
    grid = _field(raw, b"GridSize").decode("ascii")
    numeric = float(grid)
    if not re.match(r"^[0-9.+eE-]+$", grid) or numeric <= 0 or math.isnan(numeric) or math.isinf(numeric):
        raise ValueError("Cannot verify Layout's current grid")
    return grid


def restore_grid(lw, grid):
    """Freeze Layout's automatic sizing at the original viewport scale."""
    original = float(grid)
    temporary = original * 2.
    if math.isinf(temporary):
        temporary = original / 2.
    if (math.isnan(temporary) or math.isinf(temporary) or temporary <= 0. or temporary == original):
        raise ValueError("Cannot verify a distinct Layout grid size")
    # Setting the existing value can report success but leave automatic
    # sizing active. An actual change and return preserves the grid after
    # Layout has had an opportunity to evaluate the replacement geometry.
    try:
        apply.command(lw, "GridSize", format(temporary, ".17g"))
    finally:
        apply.command(lw, "GridSize", grid)
        apply.command(lw, "RefreshNow")


def _same_rows(prior, current):
    if len(prior) != len(current):
        return False
    return all(a == b or (a.strip().startswith(b"Key ") and
                         b.strip().startswith(b"Key ") and scenes._same_key(a, b))
               for a, b in zip(prior, current))


def _default_scene_fingerprint(raw):
    lines, roots, count = raw.splitlines(True), {}, Counter()
    content_rows = []
    for index, line in _top_level(raw):
        fields = line.strip().split(None, 1)
        if fields in ([b"DataOverlayLabel"], [b"MultiLayerPath"], [b"MultiLayerFilename"]):
            lines[index] = fields[0] + b"\n"
            continue
        if len(fields) != 2:
            continue
        field, value = fields
        if field == b"ContentDir":
            content_rows.append(index)
        elif field == b"FramesPerSecond":
            if value not in (b"24", b"30"):
                return None
            count[field] += 1
            lines[index] = b"FramesPerSecond\n"
        elif field == b"NavigationDesiredDevice":
            if value not in (b"Mouse", b"Keyboard"):
                return None
            count[field] += 1
            lines[index] = b"NavigationDesiredDevice\n"
        elif field == b"ViewXYWidthHeight":
            try:
                dimensions = [int(word) for word in value.split()]
            except ValueError:
                return None
            if len(dimensions) != 4 or min(dimensions[2:]) <= 0:
                return None
            count[field] += 1
            lines[index] = b"ViewXYWidthHeight\n"
        elif field in _DEFAULT_RENDER_SUFFIXES:
            path = value.decode("utf-8").replace("\\", "/")
            if path.startswith(":"):
                path = "/" + path[1:]
            suffix = _DEFAULT_RENDER_SUFFIXES[field]
            if not os.path.isabs(path) or not path.endswith(suffix) or path.startswith("//"):
                return None
            root = path[:-len(suffix)]
            if not os.path.isabs(root) or field in roots:
                return None
            roots[field] = os.path.normcase(os.path.realpath(root))
            count[field] += 1
            lines[index] = field + b"\n"
    if (len(content_rows) > 1 or len(roots) != 2 or len(set(roots.values())) != 1 or
            count != {b"ViewXYWidthHeight": 4, b"SaveRGBImagesPrefix": 1, b"SaveAlphaImagesPrefix": 1,
                      b"FramesPerSecond": 1, b"NavigationDesiredDevice": 1}):
        return None
    for index in content_rows:
        del lines[index]
    while lines and not lines[-1].strip():
        lines.pop()
    return wire.digest(b"".join(lines))


def _pristine_default(raw, poses):
    if _default_scene_fingerprint(raw) != _DEFAULT_SCENE_SHA or set(poses) != set(_DEFAULT_POSES):
        return False
    for item, expected in _DEFAULT_POSES.items():
        rows = poses[item]
        if len(rows) != 20:
            return False
        for row, default in zip(rows, expected * 5):
            if len(row) != 3 or not all(_same_channel(value, wanted) for value, wanted in zip(row, default)):
                return False
    return True


def _fresh_camera_position(prior, current):
    """Verify that only the pristine camera's static world position changed."""
    camera = "30000000"
    if (set(prior) != set(current) or any(rows != current[key] for key, rows in prior.items() if key != camera)):
        raise ValueError("An existing Layout item pose changed during addition")
    old, new = prior[camera], current[camera]
    if not new or len(new) != len(old):
        raise ValueError("Cannot verify Layout's default camera framing")
    position = new[0]
    if (len(position) != 3 or
            any(math.isnan(value) or math.isinf(value) for value in position)):
        raise ValueError("Cannot verify Layout's default camera framing")
    for at in range(0, len(new), 4):
        if new[at] != position or new[at + 1:at + 4] != old[at + 1:at + 4]:
            raise ValueError("Layout changed more than its default camera framing")
    return position


def _camera_position_keys(raw):
    lines = raw.splitlines(True)
    camera = _items(raw).get(b"30000000")
    motion = next((index for index, line in _top_level(raw) if camera is not None and index > camera
                   and line.strip() == b"CameraMotion"), None)
    if motion is None or lines[motion + 1].strip() != b"NumChannels 6":
        raise ValueError("Cannot verify Layout's default camera motion")
    keys = []
    for channel in range(3):
        start = motion + 2 + channel * 6
        rows = [line.strip() for line in lines[start:start + 6]]
        if (len(rows) != 6 or rows[:3] != [b"Channel %d" % channel, b"{ Envelope", b"1"] or
                rows[4:] != [b"Behaviors 1 1", b"}"]):
            raise ValueError("Cannot verify Layout's default camera motion")
        fields = rows[3].split()
        if len(fields) != 10 or fields[0] != b"Key" or fields[2:] != [b"0"] * 8:
            raise ValueError("Cannot verify Layout's default camera framing key")
        keys.append((start + 3, fields[1]))
    return keys


def _compare_framed_camera(before, after, position):
    """Use a comparison-only copy; the verified scene retains native framing."""
    lines = after.splitlines(True)
    for (_, prior), (index, current), expected in zip(_camera_position_keys(before), _camera_position_keys(after), position):
        if not _same_channel(current, expected):
            raise ValueError("The serialized camera framing differs from its live pose")
        lines[index] = re.sub(br"(^\s*Key\s+)[^\s]+", lambda match: match.group(1) + prior,
                              lines[index], count=1)
    return b"".join(lines)


def _content_rows(raw, expected):
    records = [(index, line.split(None, 1)) for index, line in _top_level(raw)
               if line.split(None, 1)[:1] == [b"ContentDir"]]
    if len(records) > 1 or any(len(fields) != 2 or _content_path(fields[1].strip()) != expected
                               for _, fields in records):
        raise ValueError("Scene copy disagrees with Layout's content directory")
    return [index for index, _ in records]


def check_addition(before, after, model, content_dir=None):
    """Return the one added ID only if every old scene line is preserved."""
    old, new = _items(before), _items(after)
    added = set(new) - set(old)
    if len(added) != 1 or set(old) - set(new):
        raise ValueError("Expected exactly one new item and all previous IDs")
    key = next(iter(added))
    prev, current = before.splitlines(True), after.splitlines(True)
    start = new[key]
    previous_content = _content_rows(before, content_dir) if content_dir is not None else []
    current_content = _content_rows(after, content_dir) if content_dir is not None else []
    if not any(identity.startswith(b"1") for identity in old):
        remove = []
        # Layout serializes no CurrentObject field in a wholly empty model
        # list. The new first prop gives that field the valid index zero.
        previous = [i for i, line in _top_level(before) if line.startswith(b"CurrentObject ")]
        added_selection = [i for i, line in _top_level(after) if line.startswith(b"CurrentObject ")]
        if not previous and len(added_selection) == 1:
            index = added_selection[0]
            if current[index].strip() != b"CurrentObject 0" or index <= start:
                raise ValueError("Unexpected first Layout object selection")
            remove.append(index)
        # A transformed first-object import into an empty scene can make
        # Layout serialize the already active ContentDir for the first time.
        # Compare without that one equivalent row, leaving the verified copy
        # itself intact. Populated scenes still use the strict row comparison.
        if not previous_content and current_content:
            index = current_content[0]
            if index <= start:
                raise ValueError("Unexpected Layout content directory record")
            remove.append(index)
        for index in sorted(remove, reverse=True):
            del current[index]
    end = start + len(current) - len(prev)
    if end <= start:
        raise ValueError("Layout did not serialize an added prop")
    # The serializer can place the separator blank line just before the added
    # block. Remove a contiguous insertion and require the old rows to match.
    if not _same_rows(prev, current[:start] + current[end:]):
        if start == 0 or current[start - 1].strip() or not _same_rows(
                prev, current[:start - 1] + current[end - 1:]):
            raise ValueError("Layout changed existing scene data during addition")
        end -= 1
    record = _LOAD.match(current[start])
    if not record or record.group(2) != b"1":
        raise ValueError("The added item is not on layer 1")
    if record.group(6).decode("utf-8") != model.replace("\\", "/"):
        raise ValueError("The added item does not use the staged model")
    uses = [line for _, line in _top_level(after) if _LOAD.match(line)
            and _LOAD.match(line).group(6) == record.group(6)]
    if len(uses) != 1:
        raise ValueError("The added object file has multiple uses")
    block = b"".join(current[start:end])
    if any(line.split(None, 1)[0] in (b"ParentItem", b"TargetItem", b"GoalObject")
           for _, line in _top_level(b"LWSC\n8\n" + block) if line.strip()):
        raise ValueError("The new prop has an unexpected scene dependency")
    return key.decode("ascii")


def _node_records(data):
    """Identify node graph entries, retaining explicit attribute bytes."""
    records = list(mesh._chunks(data))
    attrs = {}
    for kind, body, _ in records:
        if kind == b"FORM" and body[:4] == b"ENTR":
            entry = dict((k, d) for k, d, _ in mesh._chunks(body[4:]) if k != b"TAG ")
            name = entry.pop(b"NAME", None)
            if not name or name in attrs:
                raise ValueError("Ambiguous surface attribute name")
            attrs[name] = entry
    return records, attrs


def _compare_forms(expected, actual, context=None):
    """Compare authored fields, allowing Layout to serialize default metadata.

    Layout 2025 expands each material node with default attributes and UI
    metadata on first load. The authored values and all connection records
    still have to match precisely, including image clips checked separately.
    """
    old, attrs = _node_records(expected)
    new, native = _node_records(actual)
    if attrs:
        if any(native.get(name) != value for name, value in attrs.items()):
            raise ValueError("Layout changed exported material parameters")
        old = [(k, d, r) for k, d, r in old if not (k == b"FORM" and d[:4] == b"ENTR")]
        new = [(k, d, r) for k, d, r in new if not (k == b"FORM" and d[:4] == b"ENTR")]
    if context == b"NROT":
        old = [(k, d, r) for k, d, r in old if k != b"NSTA"]
        new = [(k, d, r) for k, d, r in new if k != b"NSTA"]
    if context == b"NTAG":
        new = [(k, d, r) for k, d, r in new if k not in (b"NPRW", b"NCOL")]
    if context == b"SURF":
        new = [(k, d, r) for k, d, r in new if not (k == b"FORM" and d[:4] == b"SSHA"
               and not any(x == b"FORM" and y[:4] == b"SSHA" for x, y, _ in old))]
    if len(old) != len(new):
        raise ValueError("Layout changed the exported surface graph")
    for (kind, data, _), (other, got, _) in zip(old, new):
        if kind != other:
            raise ValueError("Layout reordered or changed the exported surface graph")
        if kind == b"FORM" and data[:4] == got[:4]:
            _compare_forms(data[4:], got[4:], data[:4])
        elif data != got:
            raise ValueError("Layout changed the exported surface graph data")


def verify_import(expected, actual):
    """Verify geometry, assignments, UVs and the exported material graph."""
    mesh.verify_mesh(expected, actual)
    old, new = mesh._load(expected, "Exported model"), mesh._load(actual, "Loaded model")
    if old.layer[0] != 0:
        raise ValueError("Send a single ordinary layer-1 object")
    if old.clips != new.clips or set(old.surfaces) != set(new.surfaces):
        raise ValueError("Layout changed image clips or assigned materials")
    for name in old.surfaces:
        # An unchanged native model can use the strict verifier. An exported
        # model may expand authored nodes and add native surface defaults.
        if old.surfaces[name] != new.surfaces[name]:
            _compare_forms(old.surfaces[name][4:], new.surfaces[name][4:], b"SURF")


def _same_pivot_coordinate(field, expected):
    # LAYR stores f32 coordinates. Layout's text serializer may use a
    # shorter decimal spelling of that same coordinate.
    value = float(field)
    if math.isinf(value) or math.isnan(value):
        return False
    try:
        return struct.pack(">f", value) == struct.pack(">f", expected) or value == expected
    except (OverflowError, struct.error):
        return False


def _placement_values(pivot, placement):
    """The scene-merge route uses local points and an explicit static S/R/T."""
    if placement is None:
        return tuple(pivot) + (0., 0., 0., 1., 1., 1.)
    if tuple(pivot) != (0., 0., 0.):
        raise ValueError("Invalid local layer for a signed Layout placement")
    return tuple(source.placement_values(placement))


def _same_channel(value, expected):
    # These channels originate in double-precision scene text, but Layout
    # evaluates the channels as f32. Allow that rounding in both readbacks.
    value = float(value)
    return (not math.isnan(value) and not math.isinf(value) and
            abs(value - expected) <= abs(expected) * 2e-7)


def _motion_identity(block, pivot, placement=None):
    # LoadObject initializes position from the layer pivot. A one-object
    # scene import instead initializes it from the signed nine static keys.
    expected = _placement_values(pivot, placement)
    start = block.find(b"ObjectMotion\n")
    finish = block.find(b"RotationOrder", start)
    if start < 0 or finish < 0:
        raise ValueError("Cannot verify the new prop's placement")
    motion = block[start:finish]
    channels = re.split(br"(?m)^Channel ([0-8])\s*\n", motion)
    if (channels[0].strip() != b"ObjectMotion\nNumChannels 9" or
            channels[1::2] != [str(i).encode("ascii") for i in range(9)]):
        raise ValueError("Unexpected new Layout motion channels")
    for index, envelope in enumerate(channels[2::2]):
        rows = [line.strip() for line in envelope.splitlines()]
        if (len(rows) not in (4, 5) or rows[:2] != [b"{ Envelope", b"1"] or
                rows[-1] != b"}" or (len(rows) == 5 and rows[3] != b"Behaviors 1 1")):
            raise ValueError("Unexpected new Layout motion envelope")
        fields = rows[2].split()
        if len(fields) != 10 or fields[0] != b"Key" or any(float(value) != 0 for value in fields[2:]):
            raise ValueError("The imported prop has an unexpected transform")
        if placement is not None:
            correct = _same_channel(fields[1], expected[index])
        elif index < 3:
            correct = _same_pivot_coordinate(fields[1], expected[index])
        else:
            correct = float(fields[1]) == expected[index]
        if not correct:
            raise ValueError("The imported prop has an unexpected transform")
    scene = b"LWSC\n8\n" + block
    if _field(scene, b"RotationOrder") != b"3":
        raise ValueError("The imported prop has an unexpected rotation order")
    position = _field(scene, b"PivotPosition").split()
    rotation = _field(scene, b"PivotRotation").split()
    if (len(position) != 3 or not all(_same_pivot_coordinate(value, coordinate)
                                     for value, coordinate in zip(position, pivot))
            or len(rotation) != 3 or any(float(value) != 0 for value in rotation)):
        raise ValueError("The imported prop has an unexpected pivot")


def _validate_placement(after, key, pivot, placement=None):
    lines = after.splitlines(True)
    start = _items(after)[key.encode("ascii")]
    # New prop has no bones and therefore terminates at another item record
    # or just before the following scene attributes. The first motion channels
    # and pivot values belong to the new object.
    end = next((i for i, line in _top_level(after) if i > start and _ITEM.match(line)), len(lines))
    _motion_identity(b"".join(lines[start:end]), pivot, placement)


def _verify_live_placement(lw, key, pivot, placement=None):
    info, item = lw.LWItemInfo(), apply._target(lw, key)
    time = lw.LWInterfaceInfo().curTime
    expected = _placement_values(pivot, placement)
    for parameter, values in ((lw.LWIP_POSITION, expected[:3]), (lw.LWIP_W_POSITION, expected[:3]),
                              (lw.LWIP_PIVOT, pivot), (lw.LWIP_ROTATION_ITEM, expected[3:6]),
                              (lw.LWIP_SCALING, expected[6:])):
        live = tuple(info.param(item, parameter, time))
        if placement is None or parameter == lw.LWIP_PIVOT:
            correct = live == values
        else:
            correct = len(live) == 3 and all(_same_channel(value, wanted) for value, wanted in zip(live, values))
        if not correct:
            raise ValueError("The added Layout item's live placement differs from the staged model")


def _placed_point(point, placement):
    # Layout RotationOrder 3 is Ry(heading) Rx(pitch) Rz(bank). Apply this
    # directly to the staged local mesh point, independently of the SDK pose.
    position, rotation, scale = placement[:3], placement[3:6], placement[6:]
    h, p, b = rotation
    x, y, z = [value * size for value, size in zip(point, scale)]
    x, y = math.cos(b) * x - math.sin(b) * y, math.sin(b) * x + math.cos(b) * y
    y, z = math.cos(p) * y - math.sin(p) * z, math.sin(p) * y + math.cos(p) * z
    x, z = math.cos(h) * x + math.sin(h) * z, -math.sin(h) * x + math.cos(h) * z
    return tuple(value + offset for value, offset in zip((x, y, z), position))


def _verify_world_points(lw, key, prop, placement):
    """Verify the live base and evaluated world mesh, with f32 transform error."""
    object_info, item = lw.LWObjectInfo(), apply._target(lw, key)
    if object_info.layerLoaded(item) not in (0, 1):
        raise ValueError("The added Layout item does not load layer 1")
    live = object_info.meshInfo(item, True)
    iterator = live.createMeshIterator(lw.LWMESHITER_POINT)
    remaining = Counter(prop.points)
    try:
        while True:
            identity = live.iterateMesh(iterator)
            if not identity:
                break
            point = tuple(live.pntBasePos(identity))
            if remaining[point] <= 0:
                raise ValueError("The added Layout item's live local geometry differs from the staged model")
            remaining[point] -= 1
            actual = tuple(live.pntOtherPos(identity))
            expected = _placed_point(point, placement)
            # World points involve several f32 products and sums, including
            # possible cancellation after large local or translation values.
            magnitude = sum(abs(value * size) for value, size in zip(point, placement[6:]))
            for got, wanted, offset in zip(actual, expected, placement[:3]):
                if (math.isnan(got) or math.isinf(got) or math.isinf(wanted) or math.isnan(wanted) or
                        abs(got - wanted) > 5e-7 * max(1., magnitude + abs(offset))):
                    raise ValueError("The added Layout item's world geometry differs from the staged placement")
            if len(actual) != 3:
                raise ValueError("Cannot verify the added Layout item's world geometry")
    finally:
        live.destroyMeshIterator(iterator)
    if any(remaining.values()):
        raise ValueError("The added Layout item's live local geometry is incomplete")


def restore_selection(lw, previous, hidden=None):
    """Restore an exact selected item list, including Layout's empty state."""
    if hidden and hidden not in apply.selected(lw):
        apply.select(lw, hidden)
    if previous == apply.selected(lw):
        return
    if previous:
        apply.select(lw, previous[0])
        for key in previous[1:]:
            apply.command(lw, "AddToSelection", key)
    else:
        for key in apply.selected(lw):
            apply.command(lw, "RemoveFromSelection", key)
    if apply.selected(lw) != previous:
        raise ValueError("Layout did not restore the exact previous selection")


class Addition(object):
    def __init__(self, lw, folder, valid):
        self.lw, self.folder, self.valid = lw, folder, valid
        self.model = os.path.join(folder, "model.lwo")
        self.backup = os.path.join(folder, "before.lws")
        self.after = os.path.join(folder, "verified.lws")
        self.scene = scene_name(lw)
        self.previous = apply.selected(lw)
        self.frame = lw.LWInterfaceInfo().curTime
        self.prior = objects(lw)
        self.hidden = None
        self.grid = None
        self.changed = False
        self.backups = {}

    def check(self):
        if (not self.valid() or scene_name(self.lw) != self.scene or
                self.lw.LWInterfaceInfo().curTime != self.frame):
            raise ValueError("The active Layout scene or frame changed")

    def snapshot(self, name):
        path = os.path.join(self.folder, name)
        self.check()
        raw = apply.copy(self.lw, path, scene=True)
        self.check()
        return normalize_snapshot(self.lw, raw)

    def restore_selection(self):
        self.check()
        restore_selection(self.lw, self.previous, self.hidden)
        if self.previous != apply.selected(self.lw):
            raise ValueError("Layout did not restore the previous selection")
        self.check()

    def restore_view(self):
        self.restore_selection()
        restore_grid(self.lw, self.grid)
        self.check()

    def _capture_prior_objects(self, before):
        # Capture every original loaded object, including unsaved surface edits.
        # A shared or multilayer object has file-wide SaveObjectCopy semantics;
        # take one copy per actual file to keep its references together.
        recoveries = {}
        try:
            for key, path in self.prior.items():
                if path is None:
                    continue
                identity = wire.identity(path)
                if identity not in recoveries:
                    self.check()
                    apply.select(self.lw, key)
                    name = os.path.join(self.folder, "prior-" + key + ".lwo")
                    data = apply.copy(self.lw, name)
                    # Keep a separate durable copy of each affected live file.
                    if data != wire.read(name):
                        raise ValueError("Could not verify the Layout recovery object")
                    recoveries[identity] = (key, name, data)
                    self.backups[key] = (name, data)
        finally:
            self.restore_selection()
        lines = before.splitlines(True)
        for index, line in _top_level(before):
            match = _LOAD.match(line)
            if match:
                source = match.group(6).decode("utf-8")
                copied = recoveries[wire.identity(source)][1].replace("\\", "/").encode("utf-8")
                lines[index] = b"".join(match.group(i) for i in range(1, 6)) + copied + (match.group(7) or b"")
        recovery = b"".join(lines)
        wire.publish(self.backup, recovery)
        if wire.read(self.backup) != recovery:
            raise ValueError("Could not verify the Layout scene recovery copy")

    def prepare(self):
        self.check()
        self.poses = pose_samples(self.lw)
        self.snapshot("warm.lws")
        before = self.snapshot("original.lws")
        # Reuse the existing scene dependency safety parser without an
        # existing target. Unknown dynamics, cross-object plug-ins, and
        # incomplete item records must refuse before touching the scene.
        scenes._read(before, b"00000000")
        if not self.previous and self.prior:
            raise ValueError("Layout cannot restore an empty selection in a populated shot. Select an existing item and send again")
        self.grid = verified_grid(before)
        old_objects = [key.decode("ascii") for key in _items(before) if key.startswith(b"1")]
        # Scene object indexes follow their position in the serialized file,
        # not dictionary iteration order.
        old_objects.sort(key=lambda key: _items(before)[key.encode("ascii")])
        if old_objects:
            current = int(_field(before, b"CurrentObject"))
            if not 0 <= current < len(old_objects):
                raise ValueError("Cannot verify Layout's last selected object")
            self.hidden = old_objects[current]
        self._capture_prior_objects(before)
        ready = self.snapshot("ready.lws")
        if not _same_rows(before.splitlines(True), ready.splitlines(True)):
            raise ValueError("The original scene changed during recovery snapshot")
        return before

    def _verify_prior_objects(self):
        for key, (name, data) in self.backups.items():
            self.check()
            apply.select(self.lw, key)
            actual = apply.copy(self.lw, name[:-4] + "-after.lwo")
            if actual != data:
                # Saving a second copy should be byte stable for an already
                # native object. Do not assume the original shading survived.
                raise ValueError("An existing Layout object changed during addition")

    def _finalize_default_camera(self, before, verified_poses):
        """Mark the approved native framing as the camera's current position."""
        self.check()
        info = self.lw.LWItemInfo()
        camera = info.first(self.lw.LWI_CAMERA, None)
        if not camera or "%08x" % int(camera) != "30000000":
            raise ValueError("Cannot verify Layout's default camera identity")
        poses = pose_samples(self.lw)
        if any(poses.get(key) != rows for key, rows in verified_poses.items()):
            raise ValueError("Layout changed a verified pose before camera finalization")
        position = tuple(info.param(camera, self.lw.LWIP_POSITION, self.frame))
        if (position != poses["30000000"][0] or any(math.isnan(value) or math.isinf(value) for value in position)
                or not all(_same_channel(value, wanted) for (_, value), wanted in zip(_camera_position_keys(before), position))):
            raise ValueError("Cannot verify the exact current default camera position")
        if apply.selected(self.lw) != self.previous:
            raise ValueError("Layout changed the selection before camera finalization")
        # An explicit, identical PositionByItemID prevents Layout from
        # repeatedly framing this fresh default camera on later replacements.
        # It names the camera directly, so no selection or key edit is needed.
        argument = "30000000 " + " ".join(format(value, ".17g") for value in position)
        apply.command(self.lw, "PositionByItemID", argument)
        apply.command(self.lw, "RefreshNow")
        self.check()
        if apply.selected(self.lw) != self.previous or pose_samples(self.lw) != poses:
            raise ValueError("Layout changed a verified pose or selection during camera finalization")
        after = self.snapshot("camera-finalized.lws")
        if after != before:
            raise ValueError("Layout changed the verified scene during camera finalization")
        return after

    def apply(self, staged, authorize, placement=None, import_scene=None):
        prop = mesh._load(staged, "Staged model")
        if prop.layer[0] != 0:
            raise ValueError("Send a single ordinary layer-1 object")
        _placement_values(prop.layer[1], placement)
        if (placement is None) != (import_scene is None):
            raise ValueError("Expected a verified one-prop scene import for the signed placement")
        if wire.read(self.model) != staged:
            raise ValueError("The staged model changed")
        apply.source(self.model, ".lwo")
        content = content_directory(self.lw) if placement is not None else None
        before = self.prepare()
        self.check()
        fresh_native = not self.prior and self.scene in ("", "(unnamed)")
        if fresh_native and not _pristine_default(before, self.poses):
            raise ValueError("Save and reopen this non-default empty Untitled Layout scene before sending to preserve its camera")
        fresh_content = content
        if fresh_native and placement is None:
            try:
                fresh_content = content_directory(self.lw)
                _content_rows(before, fresh_content)
            except _UnverifiedContentDirectory:
                # LoadObject does not import a scene's content settings. If
                # its existing content directory is relative or unavailable,
                # keep every serialized content row under exact comparison.
                fresh_content = None
        elif fresh_content is not None:
            _content_rows(before, fresh_content)
        authorize()
        if wire.read(self.model) != staged or objects(self.lw) != self.prior:
            raise ValueError("The staged model or active scene changed before addition")
        if fresh_content is not None and content_directory(self.lw) != fresh_content:
            raise ValueError("Layout's content directory changed before addition")
        try:
            if placement is None:
                self.changed = True
                apply.command(self.lw, "LoadObject", self.model)
            else:
                # The guarded callback marks changed only when it actually
                # attempts the command, after its final authorization checks.
                import_scene()
                if not self.changed:
                    raise ValueError("The verified scene import did not attempt an addition")
            self.check()
            current = objects(self.lw)
            added = set(current) - set(self.prior)
            if len(added) != 1 or any(current.get(key) != name for key, name in self.prior.items()):
                raise ValueError("Existing object IDs or paths changed")
            target = next(iter(added))
            if not apply.same(current[target], self.model):
                raise ValueError("The new Layout item has the wrong object file")
            apply.select(self.lw, target)
            actual = apply.copy(self.lw, os.path.join(self.folder, "readback.lwo"))
            verify_import(staged, actual)
            self._verify_prior_objects()
            # A blank Layout has no current item. The first imported prop
            # becomes its current object; all pre-existing selections and
            # hidden object indexes still have to be restored in open shots.
            if not self.prior and not self.previous:
                self.previous = [target]
            self.restore_view()
            current_poses = pose_samples(self.lw, self.poses)
            framed_position = None
            if current_poses != self.poses:
                if not fresh_native:
                    raise ValueError("An existing Layout item pose changed during addition")
                framed_position = _fresh_camera_position(self.poses, current_poses)
            after = self.snapshot("after.lws")
            if fresh_content is not None and content_directory(self.lw) != fresh_content:
                raise ValueError("Layout's content directory changed during addition")
            comparison = _compare_framed_camera(before, after, framed_position) if framed_position is not None else after
            if check_addition(before, comparison, self.model, fresh_content) != target:
                raise ValueError("Scene copy and live Layout item identities disagree")
            _validate_placement(after, target, prop.layer[1], placement)
            _verify_live_placement(self.lw, target, prop.layer[1], placement)
            if placement is not None:
                _verify_world_points(self.lw, target, prop, placement)
            if fresh_native:
                after = self._finalize_default_camera(after, current_poses)
                if fresh_content is not None and content_directory(self.lw) != fresh_content:
                    raise ValueError("Layout's content directory changed during camera finalization")
            wire.publish(self.after, after)
            if wire.read(self.after) != after or wire.read(self.model) != staged:
                raise ValueError("The verified scene or staged model changed")
            self.check()
            return target, wire.digest(after), wire.digest(staged)
        except Exception as error:
            if not self.changed:
                raise
            # No generic Undo or Delete command can safely restore an arbitrary
            # artist shot after a failed LoadObject. Retain exact recovery
            # evidence and block another attempt until the live result is checked.
            if self.valid() and scene_name(self.lw) == self.scene:
                try:
                    self.restore_view()
                except Exception:
                    pass
            raise apply.RestoreError("Addition unconfirmed (%s). Check the open scene and recovery %s" %
                                     (error, self.backup))


def verify_current(lw, folder, target, valid, placement=None):
    """Independently inspect the same live item before accepting a delayed receipt."""
    check = Addition(lw, folder, valid)
    check.check()
    if not check.previous:
        raise ValueError("Select an existing Layout item before checking the added prop")
    original = wire.read(check.model)
    verified = wire.read(check.after)
    prop = mesh._load(original, "Previously staged model")
    _validate_placement(verified, target, prop.layer[1], placement)
    if not check.prior.get(target) or not apply.same(check.prior[target], check.model):
        raise ValueError("The previously added Layout item is missing or changed")
    # Use unique scratch names, so a second confirmation never overwrites a
    # previous verification or the recovery evidence.
    suffix = wire.new_id()
    poses = pose_samples(lw)
    snapshot = check.snapshot("check-" + suffix + ".lws")
    check.grid = verified_grid(snapshot)
    old_objects = [key.decode("ascii") for key in _items(snapshot) if key.startswith(b"1")]
    old_objects.sort(key=lambda key: _items(snapshot)[key.encode("ascii")])
    if old_objects:
        check.hidden = old_objects[int(_field(snapshot, b"CurrentObject"))]
    try:
        apply.select(lw, target)
        check.check()
        live = apply.copy(lw, os.path.join(folder, "check-" + suffix + ".lwo"))
        verify_import(original, live)
    finally:
        check.restore_view()
    check.check()
    if pose_samples(lw) != poses:
        raise ValueError("Layout poses changed during the confirmation check")
    restored = check.snapshot("check-" + suffix + "-after.lws")
    if not _same_rows(snapshot.splitlines(True), restored.splitlines(True)):
        raise ValueError("Layout scene changed during the confirmation check")
    # The exact verified revision is the assertion made by the original send.
    # Later user edits should remain in their open shot; if they have changed
    # the target file, the model comparison above refuses to advance the link.
    return target, wire.digest(verified), wire.digest(original)
