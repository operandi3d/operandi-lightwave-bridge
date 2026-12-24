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
        said = host.export_file(str(temp), format="lwo3", items=[item]) or []
        if notes is not None:
            notes.extend(n for n in said if any(w in n.lower() for w in LOSSES)
                         and n not in notes)
        new = temp.read_bytes()
        if path.exists() and path.read_bytes() == new:
            return False
        os.replace(temp, path)
        return True
    finally:
        if temp.exists():
            temp.unlink()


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
    added, updated, notes = [], [], []
    for mesh in meshes:
        path = links.get(mesh["id"])
        if path is None:
            path = str(new_path(folder, mesh["name"], links.values()))
            links[mesh["id"]] = path
            host.set_tag(mesh["id"], TAG, path)
            write_object(host, mesh["id"], path, notes)
            added.append(path)
        else:
            write_object(host, mesh["id"], path, notes)
            updated.append(path)
    messages.request("add", added + updated)
    count = len(meshes)
    return "Sent %d mesh%s to Layout%s" % (count, "" if count == 1 else "es",
                                           _losses(notes))


def _losses(notes):
    """Prints what didn't carry over to the Script Console; a hint for the
    status line."""
    for note in notes:
        print("LightWave Bridge: " + note)
    if not notes:
        return ""
    return ". Some settings didn't carry over (see Script Console)"


def update(host, force=False):
    """Update Layout: rewrite every sent mesh whose export changed and ask
    Layout to reload those. With force, reload them all."""
    changed = []
    for item, path in linked(host).items():
        if write_object(host, item, path) or force:
            changed.append(path)
    if not changed:
        return "Layout is up to date"
    messages.request("update", changed)
    count = len(changed)
    return "Updated %d mesh%s in Layout" % (count, "" if count == 1 else "es")


class AutoUpdate:
    """Near-live updates: once the undo history has moved (an edit, an
    undo or a redo) and then stayed still for one tick, update Layout.
    Ticking does nothing otherwise, so a quiet scene costs one history read
    a tick."""

    def __init__(self, host):
        self.host = host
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
        if not enabled or mark == self.sent or not settled:
            return None
        self.sent = mark
        if not linked(self.host):
            return None
        return update(self.host)
