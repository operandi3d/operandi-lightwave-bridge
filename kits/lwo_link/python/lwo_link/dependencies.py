"""Check the uses of layers whose point or face indices are about to change."""
from .lwo3 import LinkError

# Layout 2025 writes these entries even on a plain mesh. A disabled
# displacement stack is harmless. Unknown mesh plugins may index points.
DISPLACEMENTS = (b"_NodalDisplacement", b"_SurfaceDisplacement", b"_DisplacementMap")
ITEMS = (b"LoadObjectLayer", b"AddNullObject", b"AddLight", b"AddCamera")


def _id(word):
    try:
        return int(word, 16)
    except ValueError:
        raise LinkError("Cannot verify a Layout item reference")


def _plugin(header, body, disabled):
    if len(header) != 4:
        raise LinkError("Cannot check a Layout mesh plug-in")
    kind, name = header[1], header[3]
    if kind == b"MeshDeformerHandler":
        if name == b"_Bones" and not body:
            return
        if name == b"_Morphing" and disabled:
            return
        if name in DISPLACEMENTS and disabled:
            return
    if kind == b"MeshModifierHandler" and name == b"_Subdivision" and not body:
        return
    if kind == b"PrimitiveHandler" and name == b"MeshPrimitive":
        return
    raise LinkError("Layout plug-in %s may depend on point order. Keep the original topology"
                    % name.decode("utf-8", "replace"))


def check(scene, targets, changed):
    """Match the actual load IDs, including other uses of the same layer.

    A mesh can be a morph target of another object. Read those references
    even outside the edited object's block. Ignore loads inside plugins.
    shot.targets has already checked the scene structure.
    """
    affected = {int(item, 16) for item, layer in (key.split(":") for key in targets)
                if int(layer) - 1 in changed}
    if not affected:
        return
    lines = [line.strip() for line in scene.splitlines() if line.strip()]
    current = None
    plugin = None
    depth = 0
    for index, line in enumerate(lines):
        parts = line.split(None, 3)
        word = parts[0]
        if word == b"MorphTarget":
            if len(parts) < 2:
                raise LinkError("Cannot verify a Layout morph target")
            target = _id(parts[1])
            if target and (target in affected or current in affected):
                raise LinkError("A Layout morph needs the original point order")
        if plugin is not None:
            if word == b"EndPlugin":
                if current in affected:
                    disabled = lines[index + 1:index + 2] == [b"PluginEnabled 0"]
                    _plugin(plugin, lines[start:index], disabled)
                plugin = None
            continue
        if word == b"{":
            depth += 1
        elif word == b"}":
            depth -= 1
        elif not depth:
            if word == b"Plugin":
                plugin, start = parts, index + 1
            elif word in ITEMS:
                current = _id(parts[2]) if word == b"LoadObjectLayer" else None
            elif current in affected:
                if word in (b"AddBone", b"BoneName", b"UseBonesFrom", b"BoneWeightMapName"):
                    raise LinkError("A Layout skeleton needs the original topology")
                # Global lighting cache settings can follow the last mesh.
                if word in (b"RadiosityCacheModulus", b"RadiosityCacheFilePath"):
                    continue
                if (b"cache" in word.lower() or b"mdd" in line.lower()
                        or word in (b"DisplacementPlugin", b"ObjectReplacement")):
                    raise LinkError("A Layout cache or deformation may depend on point order")
