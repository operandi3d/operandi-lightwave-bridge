"""Review a new Layout scene before delivering it, independent of existing shots."""
import sys

from . import scene_package
from .lwo3 import LinkError

MOTION = ("Baked motion", "Frame copies")
MODES = ("Linked base model", "Frozen shape", "Editable skeleton", *MOTION)
ACTIONS = ("sceneCheck", "sceneWrite", "sceneCancel")
RECHECK = "Check the new scene again after changing its destination, selection or contents"
_review = None


def cancel():
    global _review
    _review = None


def _selected(items, mode):
    """Include placement ancestors even when the user selected only the child."""
    by_id = {entry["id"]: entry for entry in items}
    selected = [e["id"] for e in items if e.get("selected")]
    meshes = [item for item in selected if by_id[item]["kind"] == "mesh"]
    if not meshes:
        raise LinkError("Select at least one polygon mesh for the new shot")
    if mode == "Editable skeleton" and len(meshes) != 1:
        raise LinkError("Select one skinned mesh for the editable skeleton")
    included = set(selected)
    if mode in MOTION:
        # Don't let an unselected default camera override the artist's choice.
        for kind in ("camera", "light"):
            if not any(by_id[i]["kind"] == kind for i in selected):
                included.update(e["id"] for e in items if e["kind"] == kind)
    for item in list(included):
        seen = set()
        while item is not None:
            if item in seen or item not in by_id:
                raise LinkError("Check missing or circular item parents")
            included.add(item)
            seen.add(item)
            item = by_id[item]["parent"]
    return [e["id"] for e in items if e["id"] in included], meshes


def _report(plan, mode, items, scope):
    names = {i["id"]: i["name"] for i in items}
    lines = [mode, str(plan.scene), str(plan.object),
             f"Frames {plan.first} to {plan.last} at {plan.fps:g} fps"]
    for n, item in enumerate(plan.ids, 1):
        lines.append(f"{names[item]} — Layout item and layer  {plan.targets[n]}")
    for kind in ("camera", "light"):
        names_sent = [e["name"] for e in items if e["kind"] == kind and e["id"] in scope]
        if names_sent:
            lines.append(kind.capitalize() + " — " + ", ".join(names_sent))
        elif mode in MOTION:
            lines.append(f"No {kind} in this export. Set one up in Layout before rendering.")
    if mode == "Frozen shape":
        lines.append("The current evaluated shape stays fixed. Item motion is retained. "
                     "The editable stack and any existing links stay in Operandi.")
    if mode == "Linked base model":
        lines.append("Choose Editable skeleton if you also want to pose the bones in Layout.")
    if plan.caches:
        total = sum(cache["bytes"] for cache in plan.caches)
        lines.append(f"{len(plan.caches)} point cache(s), {total:,} bytes. "
                     "Attach each cache in Layout using the companion JSON. "
                     "Mac Layout and ScreamerNet can crash on exit with MD Reader. Use Frame copies on Mac.")
    if plan.frames:
        total = sum(len(data) for _, data in plan.batch.outputs)
        lines.append(f"{len(plan.frames)} numbered LWS and LWO3 pairs, {total:,} bytes. "
                     f"Last shot  {plan.frames[-1][0].name}. Render each shot at its own frame. "
                     "Deformation is fixed within the frame.")
    if plan.record:
        lines.append("The selected models and any mesh parents will share one object link.")
    return "\n".join(lines + list(dict.fromkeys(plan.notes)))


def run(host, action, shot, mode):
    global _review
    previous = _review
    cancel()
    if action == "sceneCancel":
        return "Scene check discarded. No files changed."
    if str(mode) not in {str(i) for i in range(len(MODES))}:
        raise LinkError("Choose how the model will be used in Layout")
    mode = MODES[int(mode)]
    if action == "sceneWrite" and previous is None:
        raise LinkError(RECHECK)
    items = host.items()
    scope, meshes = _selected(items, mode)
    plan = scene_package.prepare_scene(
        host, shot, scene_items=scope,
        skeleton=meshes[0] if mode == "Editable skeleton" else None,
        link=mode in ("Linked base model", "Editable skeleton"),
        cache_ids=None if mode == "Baked motion" else (), frames=mode == "Frame copies")
    signature = (mode, scope, meshes, plan.signature())
    if action == "sceneCheck":
        _review = signature
        return _report(plan, mode, items, scope)
    if action != "sceneWrite" or previous != signature:
        raise LinkError(RECHECK)
    plan.publish(host)
    if plan.frames:
        return (f"Wrote {len(plan.frames)} separate shots. Render each at its own frame.\n"
                f"First shot  {plan.scene}\nLast shot  {plan.frames[-1][0]}")
    note = ("Save your Operandi document to keep the link. Select just the linked meshes for updates."
            if plan.record else "Existing links kept.")
    if (sys.platform == "darwin" and mode == "Linked base model"
            and plan.record and len(plan.record.ids) == 1):
        note += "\nTo update the open prop, run Operandi Connect in Layout, then use Send to Layout here."
    if plan.caches:
        note += " See " + str(plan.scene.with_suffix(".json")) + " for MD Reader settings."
    return f"Open this new shot in Layout  {plan.scene}\n{note}"
