"""Verified addition of one committed polygon prop on Layout's UI thread.

A LoadObject call has no trustworthy undo contract. Keep the original scene
and live object copies, and report uncertainty if anything cannot be proven.
"""
from __future__ import absolute_import
import math
import os
import re
import struct

import operandi_apply as apply
import operandi_live_mesh as mesh
import operandi_shot_check as scenes
import operandi_wire as wire

_LOAD = re.compile(br"^(LoadObjectLayer\s+)([1-9][0-9]*)(\s+)(1[0-9a-fA-F]{7})(\s+)([^\r\n]+)(\r?\n)?$")
_ITEM = re.compile(br"^(LoadObjectLayer|AddNullObject|AddBone|AddCamera|AddLight)\s+")
_ID = re.compile(br"^[1-4][0-9a-fA-F]{7}$")


def scene_name(lw):
    """Identify the current Layout document, including the unnamed document."""
    value = (lw.LWSceneInfo().filename or "").replace("\\", "/")
    if value.startswith(":"):
        value = "/" + value[1:]
    return os.path.realpath(value) if os.path.isabs(value) else value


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


def _same_rows(prior, current):
    if len(prior) != len(current):
        return False
    return all(a == b or (a.strip().startswith(b"Key ") and
                         b.strip().startswith(b"Key ") and scenes._same_key(a, b))
               for a, b in zip(prior, current))


def check_addition(before, after, model):
    """Return the one added ID only if every old scene line is preserved."""
    old, new = _items(before), _items(after)
    added = set(new) - set(old)
    if len(added) != 1 or set(old) - set(new):
        raise ValueError("Expected exactly one new item and all previous IDs")
    key = next(iter(added))
    prev, current = before.splitlines(True), after.splitlines(True)
    start = new[key]
    if not any(identity.startswith(b"1") for identity in old):
        # Layout serializes no CurrentObject field in a wholly empty model
        # list. The new first prop gives that field the valid index zero.
        previous = [i for i, line in _top_level(before) if line.startswith(b"CurrentObject ")]
        added_selection = [i for i, line in _top_level(after) if line.startswith(b"CurrentObject ")]
        if not previous and len(added_selection) == 1:
            index = added_selection[0]
            if current[index].strip() != b"CurrentObject 0" or index <= start:
                raise ValueError("Unexpected first Layout object selection")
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


def _motion_identity(block, pivot):
    # LoadObject initializes the item's position and pivot to LAYR's origin,
    # with the exported absolute points already in that coordinate system.
    # All nine channels must have one initial key at frame zero.
    start = block.find(b"ObjectMotion\n")
    finish = block.find(b"RotationOrder", start)
    if start < 0 or finish < 0:
        raise ValueError("Cannot verify the new prop's placement")
    motion = block[start:finish]
    channels = re.findall(br"(?m)^Channel ([0-8])\s*$", motion)
    keys = re.findall(br"(?m)^\s*Key ([^\r\n]+)$", motion)
    if channels != [str(i).encode("ascii") for i in range(9)] or len(keys) != 9:
        raise ValueError("Unexpected new Layout motion channels")
    for index, key in enumerate(keys):
        fields = key.split()
        if len(fields) != 9 or float(fields[1]) != 0:
            raise ValueError("The imported prop has an unexpected transform")
        if index < 3:
            correct = _same_pivot_coordinate(fields[0], pivot[index])
        else:
            correct = float(fields[0]) == (0.0 if index < 6 else 1.0)
        if not correct:
            raise ValueError("The imported prop has an unexpected transform")
    scene = b"LWSC\n8\n" + block
    position = _field(scene, b"PivotPosition").split()
    rotation = _field(scene, b"PivotRotation").split()
    if (len(position) != 3 or not all(_same_pivot_coordinate(value, expected)
                                     for value, expected in zip(position, pivot))
            or len(rotation) != 3 or any(float(value) != 0 for value in rotation)):
        raise ValueError("The imported prop has an unexpected pivot")


def _validate_placement(after, key, pivot):
    lines = after.splitlines(True)
    start = _items(after)[key.encode("ascii")]
    # New prop has no bones and therefore terminates at another item record
    # or just before the following scene attributes. The first motion channels
    # and pivot values belong to the new object.
    end = next((i for i, line in _top_level(after) if i > start and _ITEM.match(line)), len(lines))
    _motion_identity(b"".join(lines[start:end]), pivot)


def _verify_live_placement(lw, key, pivot):
    info, item = lw.LWItemInfo(), apply._target(lw, key)
    time = lw.LWInterfaceInfo().curTime
    for parameter, expected in ((lw.LWIP_POSITION, pivot), (lw.LWIP_W_POSITION, pivot),
                                (lw.LWIP_PIVOT, pivot), (lw.LWIP_ROTATION_ITEM, (0., 0., 0.)),
                                (lw.LWIP_SCALING, (1., 1., 1.))):
        if tuple(info.param(item, parameter, time)) != expected:
            raise ValueError("The added Layout item's live placement differs from the staged layer")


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
        apply.command(self.lw, "GridSize", self.grid)
        apply.command(self.lw, "RefreshNow")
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
        grid = _field(before, b"GridSize").decode("ascii")
        numeric = float(grid)
        if not re.match(r"^[0-9.+eE-]+$", grid) or numeric <= 0 or math.isnan(numeric) or math.isinf(numeric):
            raise ValueError("Cannot verify Layout's current grid")
        self.grid = grid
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

    def apply(self, staged, authorize):
        prop = mesh._load(staged, "Staged model")
        if prop.layer[0] != 0:
            raise ValueError("Send a single ordinary layer-1 object")
        if wire.read(self.model) != staged:
            raise ValueError("The staged model changed")
        apply.source(self.model, ".lwo")
        before = self.prepare()
        self.check()
        authorize()
        if wire.read(self.model) != staged or objects(self.lw) != self.prior:
            raise ValueError("The staged model or active scene changed before addition")
        self.changed = True
        try:
            apply.command(self.lw, "LoadObject", self.model)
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
            if pose_samples(self.lw, self.poses) != self.poses:
                raise ValueError("An existing Layout item pose changed during addition")
            after = self.snapshot("after.lws")
            if check_addition(before, after, self.model) != target:
                raise ValueError("Scene copy and live Layout item identities disagree")
            _validate_placement(after, target, prop.layer[1])
            _verify_live_placement(self.lw, target, prop.layer[1])
            wire.publish(self.after, after)
            if wire.read(self.after) != after or wire.read(self.model) != staged:
                raise ValueError("The verified scene or staged model changed")
            self.check()
            return target, wire.digest(after), wire.digest(staged)
        except Exception as error:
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


def verify_current(lw, folder, target, valid):
    """Independently inspect the same live item before accepting a delayed receipt."""
    check = Addition(lw, folder, valid)
    check.check()
    if not check.previous:
        raise ValueError("Select an existing Layout item before checking the added prop")
    original = wire.read(check.model)
    verified = wire.read(check.after)
    if not check.prior.get(target) or not apply.same(check.prior[target], check.model):
        raise ValueError("The previously added Layout item is missing or changed")
    # Use unique scratch names, so a second confirmation never overwrites a
    # previous verification or the recovery evidence.
    suffix = wire.new_id()
    poses = pose_samples(lw)
    snapshot = check.snapshot("check-" + suffix + ".lws")
    check.grid = _field(snapshot, b"GridSize").decode("ascii")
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
