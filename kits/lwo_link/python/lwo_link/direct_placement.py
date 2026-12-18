"""Read and verify a single static item placement for direct Layout delivery."""
from dataclasses import dataclass
import math
from pathlib import Path
import tempfile

from . import layers, sampled, scene_package
from .lwo3 import LinkError

# Native quaternion evaluation and LWSC decimal serialization use doubles.
# This allows roundoff, but does not accept a different evaluated placement.
MATRIX_EPS = 1e-10
ORDERS = {"Xyz": "xyz", "Xzy": "xzy", "Yxz": "yxz", "Yzx": "yzx", "Zxy": "zxy", "Zyx": "zyx"}


@dataclass(frozen=True)
class StaticPlacement:
    translation: tuple
    world: tuple
    scene_import: bool


def _matrix_close(a, b):
    return (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple))
            and len(a) == len(b) == 4 and all(isinstance(row, (list, tuple)) and len(row) == 4 for row in (*a, *b))
            and all(math.isclose(x, y, rel_tol=MATRIX_EPS, abs_tol=MATRIX_EPS)
                    for row, expected in zip(a, b) for x, y in zip(row, expected)))


def _native_matrix(translation, rotation, scale, transform):
    """Operandi applies its named Euler axes in order, then move·turn·scale."""
    order = ORDERS.get(transform.get("order", "Zxy" if transform.get("zxy") else "Xyz"))
    if order is None:
        raise LinkError("Cannot verify the prop's rotation order")
    x, y, z = rotation
    cx, sx = math.cos(x), math.sin(x)
    cy, sy = math.cos(y), math.sin(y)
    cz, sz = math.cos(z), math.sin(z)
    matrices = {"x": [[1., 0., 0.], [0., cx, -sx], [0., sx, cx]],
                "y": [[cy, 0., sy], [0., 1., 0.], [-sy, 0., cy]],
                "z": [[cz, -sz, 0.], [sz, cz, 0.], [0., 0., 1.]]}
    turn = [[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]]
    for axis in order:
        turn = sampled._mul3(matrices[axis], turn)
    return [[turn[i][j] * scale[j] for j in range(3)] + [translation[i]] for i in range(3)] + [[0., 0., 0., 1.]]


def static_placement(host, entry):
    animation = host.anim_get(entry["id"])
    transform, pivot = animation["transform"], animation["pivot"]
    if (entry.get("parent") is not None or animation["channels"] or animation.get("joint")
            or any(transform.get("shear", ())) or any(pivot["position"]) or any(pivot["rotation"])):
        raise LinkError("Use New Layout Scene for parented, animated, sheared or pivoted props")
    translation, rotation, scale = (transform[name] for name in ("translation", "rotation", "scale"))
    if (any(len(values) != 3 or not all(math.isfinite(v) for v in values)
            for values in (translation, rotation, scale)) or any(v <= 0 for v in scale)):
        raise LinkError("Use New Layout Scene for nonfinite, mirrored or zero-scale props")
    scene_import = any(rotation) or scale != [1., 1., 1.]
    models = [mesh for mesh in host.scene_snapshot(transforms=True)["meshes"]
              if mesh["id"] == entry["id"]]
    if len(models) != 1:
        raise LinkError("Cannot verify the prop's evaluated placement")
    world = models[0].get("world")
    if scene_import:
        expected = _native_matrix(translation, rotation, scale, transform)
        # The SDK snapshots world matrices by columns. Scale must also be
        # representable and invertible in Layout's single-precision range.
        if not sampled._usable(expected) or not _matrix_close(world, list(zip(*expected))):
            raise LinkError("Use New Layout Scene for props with unsupported evaluated placement")
    else:
        expected = [[1., 0., 0., 0.], [0., 1., 0., 0.], [0., 0., 1., 0.], [*translation, 1.]]
        if world != expected:
            raise LinkError("Use New Layout Scene for props with unsupported evaluated placement")
    return StaticPlacement(tuple(translation), tuple(tuple(row) for row in world), scene_import)


def _static_channels(raw):
    lines = [line.strip() for line in raw.splitlines()]
    items = [line for line in lines if line.split(None, 1)[:1] in
             ([b"LoadObjectLayer"], [b"AddNullObject"], [b"AddLight"], [b"AddCamera"], [b"AddBone"])]
    if (lines[:2] != [b"LWSC", b"8"] or len(items) != 1
            or items[0].split()[:2] != [b"LoadObjectLayer", b"1"]
            or lines.count(b"ObjectMotion") != 1 or lines.count(b"RotationOrder 3") != 1
            or lines.count(b"PivotPosition 0 0 0") != 1
            or any(line.split(None, 1)[:1] in ([b"ParentItem"], [b"TargetItem"], [b"GoalObject"],
                                               [b"UseBonesFrom"], [b"Plugin"]) for line in lines)):
        raise LinkError("The native one-prop scene export has unsupported item placement")
    start = lines.index(b"ObjectMotion") + 1
    finish = start + 1 + 9 * 6
    if finish >= len(lines) or lines[finish] != b"RotationOrder 3" or lines[start] != b"NumChannels 9":
        raise LinkError("The native one-prop scene needs nine static transform channels")
    values = []
    for index in range(9):
        row = start + 1 + index * 6
        channel = b"Channel " + str(index).encode("ascii")
        if (lines[row:row + 3] != [channel, b"{ Envelope", b"1"]
                or lines[row + 4:row + 6] != [b"Behaviors 1 1", b"}"]):
            raise LinkError("The native one-prop scene has a nonstatic transform channel")
        fields = lines[row + 3].split()
        if len(fields) != 10 or fields[0] != b"Key" or any(float(v) != 0 for v in fields[2:]):
            raise LinkError("The native one-prop scene has an unexpected transform key")
        values.append(float(fields[1]))
    if not all(math.isfinite(v) for v in values) or any(v <= 0 for v in values[6:]):
        raise LinkError("The native one-prop scene has unsupported transform values")
    return tuple(values)


def _verify_file_pose(host, placement, channels):
    axes = host.file_axes()
    if (len(axes) != 3 or any(len(axis) != 3 for axis in axes)
            or not all(math.isclose(sum(x * y for x, y in zip(a, b)), float(i == j),
                                    rel_tol=MATRIX_EPS, abs_tol=MATRIX_EPS)
                       for i, a in enumerate(axes) for j, b in enumerate(axes))):
        raise LinkError("Cannot verify the native LightWave file axes")
    # Layout is left-handed. Use the existing import-axis turn and its
    # reflected Z column to express the native evaluated matrix in file space.
    cols = [axes[0], axes[1], [-v for v in axes[2]]]
    file_to_native = [list(row) + [0.] for row in zip(*cols)] + [[0., 0., 0., 1.]]
    native_to_file = list(zip(*file_to_native))
    world = list(zip(*placement.world))
    expected = sampled._mul4(native_to_file, sampled._mul4(world, file_to_native))
    exported = sampled._local(channels)
    if not sampled._usable(exported) or not _matrix_close(exported, expected):
        raise LinkError("The native scene export does not preserve the evaluated prop placement")


def scene_export(host, entry, placement):
    """Use existing native scene export to prove local geometry and HPB channels."""
    item = entry["id"]
    layers.verify_sources(host, [item])
    with tempfile.TemporaryDirectory(prefix=".layout-static-") as scratch:
        folder = Path(scratch)
        source, old, data, staged, _, ids, mapping, notes = scene_package._geometry(
            host, folder, [entry], [item], [item])
        layers.verify_base(host, ids, staged)
        source, _ = scene_package._rewrite_loads(source, old, staged, folder, mapping)
        channels = _static_channels(source)
    _verify_file_pose(host, placement, channels)
    return data, notes, channels
