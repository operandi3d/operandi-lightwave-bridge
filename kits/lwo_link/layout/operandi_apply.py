"""Single-use, single-layer prop updates on Layout's main thread."""
from __future__ import absolute_import
import os
import re

import operandi_live_mesh as mesh
import operandi_shot_check as scenes
import operandi_wire as wire


def source(raw, ext):
    name = (raw or "").replace("\\", "/")
    if name.startswith(":"):
        name = "/" + name[1:]
    if (not os.path.isabs(name) or name.startswith("//")
            or not re.match(r"^(?:[A-Za-z]:)?/[A-Za-z0-9_./ -]+\Z", name)
            or any(p in (".", "..") for p in name.split("/"))
            or not name.lower().endswith(ext) or os.path.islink(name) or not os.path.isfile(name)):
        raise ValueError("Save a local " + ext + " file with a simple name before connecting")
    return os.path.normpath(name)


def _verify_default_adaptive_settings(raw, key):
    """The generated APS.Level map is disposable only with native defaults."""
    from operandi_direct_apply import _items
    items = _items(raw)
    start = items[key.encode("ascii")]
    end = min([index for index in items.values() if index > start] or [len(raw.splitlines())])
    block = b" ".join(b"\n".join(raw.splitlines()[start:end]).split())
    parameters = b" ".join(
        b"{ %s 0 { VariantParameter 3 0 { ParameterValue %s 0 } } }" % (name, value)
        for name, value in ((b"ObjectLevel", b"3"), (b"PolygonLevel", b"3"), (b"PolygonPixelSize", b"256")))
    aps = b"{ APS Version 1 Method 0 { VParm " + parameters + b" } }"
    expected = b"SubPatchLevel 3 3 APSDisplay " + aps + b" APSRender " + aps
    if (block.count(b"SubPatchLevel ") != 1 or block.count(b"APSDisplay ") != 1 or
            block.count(b"APSRender ") != 1 or expected not in block):
        raise ValueError("Custom Layout subdivision levels require a saved revision")


def selected(lw):
    return ["%08x" % int(item) for item in lw.LWInterfaceInfo().selected_items()]


def _target(lw, key):
    info = lw.LWItemInfo()
    obj = info.first(lw.LWI_OBJECT, None)
    while obj:
        if "%08x" % int(obj) == key:
            return obj
        obj = info.next(obj)
    raise ValueError("The linked object is missing. Reconnect in Layout")


def current(lw, key):
    return source(lw.LWObjectInfo().filename(_target(lw, key)), ".lwo")


def command(lw, action, argument=""):
    line = action if not argument else action + " " + argument.replace("\\", "/")
    if lw.command(str(line)) != 1:
        raise ValueError("Layout refused " + action)


def copy(lw, name, scene=False):
    if os.path.lexists(name):
        raise ValueError("A recovery file already exists. Reconnect before updating")
    command(lw, "SaveSceneCopy" if scene else "SaveObjectCopy", name)
    data = wire.read(name)
    if os.name != "nt":
        os.chmod(name, 0o600)
    return data


def discard(name, expected):
    """Remove only a scratch copy created and verified by this transaction."""
    if expected is None:
        return
    try:
        if wire.read(name) == expected:
            os.remove(name)
    except (IOError, OSError, ValueError):
        pass


def select(lw, key):
    command(lw, "SelectItem", key)
    if selected(lw) != [key]:
        raise ValueError("Could not select exactly the linked Layout item")


def same(a, b):
    return wire.identity(a) == wire.identity(b)


class RestoreError(ValueError):
    """Normal transfers stop if we cannot prove the previous state."""


class Update(object):
    def __init__(self, lw, shot, model, key, ticket, valid=None, private=False):
        self.valid = valid
        self.private = private
        self.lw, self.shot, self.model, self.key = lw, shot, model, key
        self.folder = os.path.dirname(shot)
        self.new = wire.sibling(model, ticket, "lwo")
        self.after = wire.sibling(shot, ticket, "lws")
        self.backup = self.after[:-4] + "-before.lws"
        self.saved = self.new[:-4] + "-before.lwo"
        self.source_copy = self.after[:-4] + "-source.lws"
        self.before = None
        self.published = False
        self.previous = selected(lw)
        self.time = lw.LWInterfaceInfo().curTime
        self.hidden = None
        self.grid = None
        self.switched = False
        self.changing = False
        self.original = wire.read(model)
        self.poses = None

    def check(self, model):
        if ((self.valid is not None and not self.valid())
                or (not self.private and not same(source(self.lw.LWSceneInfo().filename, ".lws"), self.shot))
                or not same(current(self.lw, self.key), model)
                or self.lw.LWInterfaceInfo().curTime != self.time):
            raise ValueError("The open shot, object or frame changed")

    def scene_copy(self, name):
        if not self.private:
            return copy(self.lw, name, scene=True)
        # A direct send's durable private scene may be outside Layout's
        # content folder. Resolve object paths from their live IDs.
        from operandi_direct_apply import normalize_snapshot
        scratch = name[:-4] + "-raw.lws"
        raw = copy(self.lw, scratch, scene=True)
        data = normalize_snapshot(self.lw, raw)
        wire.publish(name, data)
        discard(scratch, raw)
        return data

    def restore_selection(self, model):
        if self.switched:
            self.check(model)
            if self.private:
                from operandi_direct_apply import restore_grid, restore_selection
                restore_selection(self.lw, self.previous, self.hidden)
                self.check(model)
                restore_grid(self.lw, self.grid)
                self.check(model)
                self.switched = False
                return
            if self.hidden and self.hidden != self.key:
                select(self.lw, self.hidden)
                self.check(model)
            if selected(self.lw) != self.previous:
                select(self.lw, self.previous[0])
                self.check(model)
            if selected(self.lw) != self.previous:
                raise ValueError("Layout did not restore the selection")
            self.switched = False

    def snapshot(self):
        self.check(self.model)
        if self.private:
            from operandi_direct_apply import pose_samples
            self.poses = pose_samples(self.lw)
        if not self.previous or (not self.private and len(self.previous) != 1):
            raise ValueError("Leave one item selected in Layout before updating")
        self.before = self.scene_copy(self.source_copy)
        if self.private:
            from operandi_direct_apply import verified_grid
            self.grid = verified_grid(self.before)
        self.hidden = scenes.check_scene(self.before, self.folder, self.key, self.model)
        if self.hidden is None:
            raise ValueError("Cannot verify Layout's last object selection")
        self.check(self.model)
        self.switched = True
        select(self.lw, self.key)
        self.check(self.model)
        self.live = copy(self.lw, self.saved)
        self.check(self.model)
        recovery = scenes.repoint(self.before, self.folder, self.key, self.model, self.saved)
        wire.publish(self.backup, recovery)
        scenes.compare_scenes(self.before, wire.read(self.backup), self.folder,
                              self.key, self.model, self.saved)
        mesh.verify(self.live, wire.read(self.saved))

    def verify_current(self):
        """Check the accepted live mesh without replacing it or comparing shading."""
        before, live = None, None
        try:
            self.check(self.model)
            if self.private:
                from operandi_direct_apply import pose_samples
                self.poses = pose_samples(self.lw)
            if not self.previous or (not self.private and len(self.previous) != 1):
                raise ValueError("Leave one item selected in Layout before checking the update")
            before = self.scene_copy(self.source_copy)
            if self.private:
                from operandi_direct_apply import verified_grid
                self.grid = verified_grid(before)
            self.hidden = scenes.check_scene(before, self.folder, self.key, self.model)
            if self.hidden is None:
                raise ValueError("Cannot verify Layout's last object selection")
            self.check(self.model)
            self.switched = True
            select(self.lw, self.key)
            self.check(self.model)
            live = copy(self.lw, self.saved)
            self.check(self.model)
            if selected(self.lw) != [self.key]:
                raise ValueError("Layout changed the target selection during verification")
            mesh.verify_mesh(self.original, live)
        finally:
            try:
                switched = self.switched
                self.restore_selection(self.model)
                if switched and self.private:
                    self._verify_probe(before)
            finally:
                discard(self.saved, live)
                discard(self.source_copy, before)
        self.check(self.model)
        if wire.read(self.model) != self.original:
            raise ValueError("The accepted model changed during verification")
        return wire.digest(before)

    def _verify_probe(self, before):
        from operandi_direct_apply import _same_rows, pose_samples
        self.check(self.model)
        if pose_samples(self.lw, self.poses) != self.poses:
            raise ValueError("A Layout item pose changed during verification")
        name = self.after[:-4] + "-checked.lws"
        restored = self.scene_copy(name)
        try:
            if not _same_rows(before.splitlines(True), restored.splitlines(True)):
                raise ValueError("The Layout scene changed during verification")
        finally:
            discard(name, restored)
        self.check(self.model)

    def swap(self, expected, model, data, suffix, authorize=None):
        self.check(expected)
        self.switched = True
        select(self.lw, self.key)
        self.check(expected)
        # Never ReplaceObjectLayer. On the Phase 0 rig it removed the item
        # and all bones while reporting success. Only whole, plain props here.
        if authorize is not None:
            authorize()
        self.changing = True
        command(self.lw, "ReplaceWithObject", model)
        self.check(model)
        if selected(self.lw) != [self.key]:
            raise ValueError("Layout changed the target item during the update")
        scratch = self.new[:-4] + suffix + ".lwo"
        actual = copy(self.lw, scratch)
        mesh.verify(data, actual)
        discard(scratch, actual)
        self.restore_selection(model)
        if self.private:
            from operandi_direct_apply import pose_samples
            if pose_samples(self.lw, self.poses) != self.poses:
                raise ValueError("A Layout item pose changed during the update")
        else:
            command(self.lw, "RefreshNow")
        self.check(model)

    def recover(self):
        if not self.changing:
            self.restore_selection(self.model)
            return
        # The command may have failed without actually switching objects.
        # A new shot may also reuse our item ID. Never force a second swap.
        if self.valid is not None and not self.valid():
            raise ValueError("The Layout session changed during the update")
        if same(current(self.lw, self.key), self.model):
            self.check(self.model)
            if selected(self.lw) != [self.key]:
                raise ValueError("Cannot verify the original target after the failed command")
            actual = copy(self.lw, self.new[:-4] + "-unchanged.lwo")
            mesh.verify(self.live, actual)
            self.restore_selection(self.model)
            raw = self.scene_copy(self.after[:-4] + "-unchanged.lws")
            if self.before != raw:
                raise ValueError("The original scene changed during the failed command")
            self.changing = False
            return
        # Restore the exact bytes seen by Layout, even if they held unsaved
        # shaders. Never issue a motion Undo or modify the source on disk.
        if wire.read(self.saved) != self.live:
            raise ValueError("The recovery model changed")
        self.swap(self.new, self.saved, self.live, "-restored")
        raw = self.scene_copy(self.after[:-4] + "-restored.lws")
        scenes.compare_scenes(self.before, raw, self.folder, self.key, self.model, self.saved)

    def apply(self, staged, authorize):
        data = None
        try:
            self.snapshot()
            if mesh._load(self.live, "Current Layout copy").default_adaptive_levels:
                _verify_default_adaptive_settings(self.before, self.key)
            data = mesh.merge(self.original, self.live, staged)
            wire.publish(self.new, data)
            self.published = True
            if wire.read(self.new) != data or wire.read(self.model) != self.original:
                raise ValueError("A model changed during transfer")

            def confirm():
                authorize()
                self.check(self.model)
                if wire.read(self.new) != data or wire.read(self.model) != self.original:
                    raise ValueError("The linked files changed while confirming the update")

            self.swap(self.model, self.new, data, "-verified", confirm)
            raw = self.scene_copy(self.after)
            scenes.compare_scenes(self.before, raw, self.folder, self.key, self.model, self.new)
            self.check(self.new)
            discard(self.source_copy, self.before)
            return wire.digest(data), wire.digest(raw)
        except Exception as problem:
            try:
                self.recover()
            except Exception as failure:
                raise RestoreError("Stop. Could not verify recovery (%s). Check %s" %
                                   (failure, self.backup))
            if self.changing:
                raise RestoreError("Previous shape restored. Reconnect the recovery pair %s. %s" %
                                   (self.backup, problem))
            discard(self.source_copy, self.before)
            # Keep the recovery pair even when authorisation expired.
            if self.published:
                discard(self.new, data)
            raise
