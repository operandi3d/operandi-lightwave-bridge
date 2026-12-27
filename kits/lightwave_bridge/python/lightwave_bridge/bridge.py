"""Send meshes to LightWave Layout and keep them up to date.

Each sent mesh gets its own LWO3 file, so it becomes its own Layout item,
as a Modeler layer does. The item's tag remembers its file. An update
rewrites that same file and asks Layout to reload it into the item that
already uses it, so the item keeps its motion whatever the edit (added or
deleted geometry included).

Operandi and Layout talk through two folders of small JSON files
(messages.py): requests go to Layout's inbox and its replies come back
in the outbox. The Layout side is layout/OperandiBridge.py.
"""
import filecmp
import os
import re
from pathlib import Path

from . import messages

TAG = "lightwave.object"
MESH = "mesh"
# Export notes that say a setting or mesh map didn't make it, or only
# roughly (Operandi's LWO3 export words them so).
LOSSES = ("omitted", "approximated", "unsupported", "not exported")
# Characters a file name keeps; the rest become "_".
UNSAFE = re.compile(r"[^A-Za-z0-9 ._()-]+")


class BridgeError(Exception):
    pass


def output_folder(host):
    """Where a scene's objects go: the project's exports folder when there
    is a project, else Documents. One folder per Operandi scene."""
    scene = (_ask(host, "scene_file") or {}).get("name") or "Untitled"
    scene = Path(scene).stem
    project = _ask(host, "project_paths")
    if project and (project.get("folders") or {}).get("exports"):
        base = Path(project["folders"]["exports"]) / "LightWave"
    else:
        base = Path.home() / "Documents" / "Operandi LightWave"
    return base / safe_name(scene)


def _ask(host, name):
    # Only the app answers these; headless Operandi has no file or project.
    try:
        return getattr(host, name)()
    except Exception:
        return None


def safe_name(name):
    name = UNSAFE.sub("_", name or "").strip(" .")
    return name or "Mesh"


def linked(host):
    """{item id: object path} for every mesh that has been sent."""
    return {i["id"]: i["tags"][TAG] for i in host.items(tag=TAG)
            if i["kind"] == MESH and i["tags"].get(TAG)}


def new_path(folder, name, taken):
    """A file for a newly sent mesh, named after it so the Layout item is
    too. A name another linked mesh uses gets " 2", " 3" and so on."""
    base = safe_name(name)
    taken = {os.path.normcase(str(p)) for p in taken}
    n = 1
    while True:
        stem = base if n == 1 else "%s %d" % (base, n)
        path = folder / (stem + ".lwo")
        if os.path.normcase(str(path)) not in taken and not path.exists():
            return path
        n += 1


def write_object(host, item, path, notes=None):
    """Export one mesh, in its world place, to path. Returns True when the
    file changed (a new file counts). Writes beside it first, then swaps
    it in, so Layout never reads half a file. What the export lost goes
    into notes, when given."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.stem + ".writing.lwo")
    try:
        said = _export(host, temp, item) or []
        if notes is not None:
            notes.extend(n for n in said if any(w in n.lower() for w in LOSSES)
                         and n not in notes)
        # Compared in pieces, so a big object isn't held in memory twice.
        if path.exists() and filecmp.cmp(str(temp), str(path), shallow=False):
            return False
        os.replace(temp, path)
        return True
    finally:
        if temp.exists():
            temp.unlink()


def _export(host, path, item):
    """One mesh to an LWO3 file. sync=False: Operandi doesn't force each
    file onto the disk, which took most of the time of a big send; the
    file is written again whenever the mesh changes. Operandi builds
    without it take the plain call."""
    try:
        return host.export_file(str(path), format="lwo3", items=[item], sync=False)
    except TypeError:
        return host.export_file(str(path), format="lwo3", items=[item])


def _tag_all(host, tags):
    """Sets {item id: object path} as the link tags in one undo step
    (put_items); one call per mesh on builds without it."""
    if not tags:
        return
    put = getattr(host, "put_items", None)
    if put is None:
        for item, path in tags.items():
            host.set_tag(item, TAG, path)
        return
    put([{"item": item, "tags": {TAG: path}} for item, path in tags.items()],
        label="Link to LightWave")


def selected_meshes(host):
    meshes = [i for i in host.items() if i["selected"] and i["kind"] == MESH]
    if not meshes:
        raise BridgeError("Select one or more meshes to send to Layout")
    return meshes


def send(host):
    """Send to Layout: the selected meshes go to Layout, each as its own
    item. A mesh sent before is updated in place instead of added again."""
    meshes = selected_meshes(host)
    links = linked(host)
    folder = output_folder(host)
    # Every new mesh gets its file first, all tagged in one edit: an edit
    # between two exports makes Operandi evaluate the scene again.
    new = {}
    for mesh in meshes:
        if mesh["id"] not in links:
            path = str(new_path(folder, mesh["name"], links.values()))
            links[mesh["id"]] = new[mesh["id"]] = path
    _tag_all(host, new)
    done, notes = [], []
    with Progress(host, "Sending to Layout", len(meshes)) as bar:
        for i, mesh in enumerate(meshes):
            if bar.cancelled:
                break
            bar.writing(i, mesh["name"])
            path = links[mesh["id"]]
            write_object(host, mesh["id"], path, notes)
            done.append(path)
    messages.request("add", done)
    text = "Sent %s to Layout" % _meshes(len(done))
    if len(done) < len(meshes):
        text = "Cancelled: sent %d of %s to Layout" % (len(done), _meshes(len(meshes)))
    return text + _losses(notes)


def _meshes(count):
    return "%d mesh%s" % (count, "" if count == 1 else "es")


class Progress:
    """Operandi's progress window while meshes are written, one step per
    mesh. Writing one mesh is a single export that can't report how far
    along it is, so the window names the mesh being written, and Cancel
    takes effect before the next one. Without a window nothing shows."""

    def __init__(self, host, title, total):
        self.host, self.title, self.total = host, title, total
        self.bar = None
        self.window = None

    def __enter__(self):
        make = getattr(self.host, "progress", None)
        if make is not None and self.total:
            try:
                self.window = make(self.title, total=self.total)
                self.bar = self.window.__enter__()
            except Exception:
                self.window = self.bar = None
        return self

    def __exit__(self, *error):
        if self.window is not None:
            self.window.__exit__(None, None, None)
        return False

    @property
    def cancelled(self):
        return bool(self.bar is not None and self.bar.cancelled)

    def writing(self, index, name):
        if self.bar is not None:
            self.bar.set(index, "Writing %s (%d of %d)" % (name, index + 1, self.total))


def _losses(notes):
    """Prints what didn't carry over to the Script Console; a hint for the
    status line."""
    for note in notes:
        print("LightWave Bridge: " + note)
    if not notes:
        return ""
    return ". Some settings didn't carry over (see Script Console)"


def update(host, force=False, changes=None):
    """Update Layout: rewrite the sent meshes whose export changed and ask
    Layout to reload those. With changes (a Changes), only the meshes it
    says were edited are exported; without, every sent mesh is. With
    force, every sent mesh is reloaded."""
    links = linked(host)
    todo = list(links)
    if changes is not None and not force:
        todo = changes.take(links)
    names = {i["id"]: i["name"] for i in host.items(tag=TAG)} if todo else {}
    changed = []
    with Progress(host, "Updating Layout", len(todo)) as bar:
        for i, item in enumerate(todo):
            if bar.cancelled:
                if changes is not None:
                    changes.mark(todo[i:])
                break
            bar.writing(i, names.get(item, "mesh"))
            if write_object(host, item, links[item]) or force:
                changed.append(links[item])
    if not changed:
        return "Layout is up to date"
    messages.request("update", changed)
    return "Updated %s in Layout" % _meshes(len(changed))


class Changes:
    """Which sent meshes were edited since they were last written, from
    Operandi's change events (operandi.on). Until it has seen a write, or
    after events were missed, it doesn't know, and every sent mesh is
    exported and compared as before. So is it on an Operandi without
    operandi.on."""

    # Item changes that can change a mesh's export. "transform" and
    # "hierarchy" move it in the world, so they count for the item's
    # children too.
    WHAT = {"mesh", "transform", "hierarchy", "name", "channels"}
    MOVES = {"transform", "hierarchy"}

    def __init__(self, host, kit_id=None):
        self.host = host
        self.kit = "kit:%s" % kit_id if kit_id else None
        self.dirty = None
        self.watching = []
        on = getattr(host, "on", None)
        if on is None:
            return
        try:
            for kind, fn in (("item_changed", self._items), ("material_changed", self._all),
                             ("scene_loaded", self._unknown)):
                self.watching.append(on(kind, fn))
        except Exception:
            self.close()

    def close(self):
        for handle in self.watching:
            try:
                handle.close()
            except Exception:
                pass
        self.watching = []
        self.dirty = None

    def take(self, links):
        """The sent meshes to write now, in links' order; forgets them."""
        if self.dirty is None:
            todo = list(links)
        else:
            todo = [i for i in links if i in self.dirty]
        self.dirty = set() if self.watching else None
        return todo

    def mark(self, ids):
        if self.dirty is not None:
            self.dirty.update(ids)

    def _skip(self, event):
        if event.get("kind") == "resync":
            self._unknown(event)
            return True
        return self.kit is not None and event.get("cause") == self.kit

    def _unknown(self, event):
        self.dirty = None

    def _all(self, event):
        if not self._skip(event):
            self.mark(linked(self.host))

    def _items(self, event):
        if self._skip(event) or self.dirty is None:
            return
        moved = set()
        for change in event.get("items") or []:
            what = change.get("what") or []
            what = {what} if isinstance(what, str) else set(what)
            if what & self.WHAT:
                self.dirty.add(change["id"])
            if what & self.MOVES:
                moved.add(change["id"])
        if moved:
            self.dirty.update(_below(self.host, moved))


def _below(host, ids):
    """Every item under any of ids."""
    parent = {i["id"]: i.get("parent") for i in host.items()}
    out = set()
    for item in parent:
        p = parent.get(item)
        seen = set()
        while p is not None and p not in seen:
            if p in ids:
                out.add(item)
                break
            seen.add(p)
            p = parent.get(p)
    return out


class AutoUpdate:
    """Near-live updates: once the undo history has moved (an edit, an
    undo or a redo) and then stayed still for one tick, update Layout.
    Ticking does nothing otherwise, so a quiet scene costs one history read
    a tick. While Layout is still loading what was sent before, it waits,
    so a big object isn't written again and again while Layout chews."""

    def __init__(self, host, changes=None):
        self.host = host
        self.changes = changes
        self.sent = self.state()
        self.seen = self.sent

    def state(self):
        # Undo and redo leave the mark alone but move steps between lists.
        h = self.host.history()
        return h["mark"], len(h["undo"]), len(h["redo"])

    def tick(self, enabled=True):
        mark = self.state()
        settled = mark == self.seen
        self.seen = mark
        if not enabled or mark == self.sent or not settled or messages.busy():
            return None
        self.sent = mark
        if not linked(self.host):
            return None
        return update(self.host, changes=self.changes)
