"""Build an editable LWSC 8 skeleton at setup pose, without posing the document.

Call blocks() after the owner's object motion, with the same local rest
mesh and weight maps as its LWO3 layer. Animation and controls stay native.
"""
import math
import struct

from . import sampled
from .lwo3 import LinkError

# LWSC 8 bone ids are 4bbbOOOO, one index per skeleton and a mesh owner.
BONE_COUNT = 0x1000
FIRST_OBJECT = 0x10000000
IDENTITY = [[float(i == j) for j in range(4)] for i in range(4)]
UNIT = (1., 1., 1.)
ZERO = (0., 0., 0.)
AXIS_EPS = 1e-12   # Unit vector near a pole, in double precision.


def _name(value):
    if not value or not value.isprintable() or value.strip() != value:
        raise LinkError("Give every joint and its weight map a single, non-empty line")
    return value


def _number(value):
    if not math.isfinite(value) or abs(value) > sampled.F32_MAX:
        raise LinkError("A bone transform is outside Layout's numeric range")
    return "0" if value == 0. else str(value)


def _weights(skin, mesh):
    if skin["interpolation"] not in ("local", "linear"):
        raise LinkError("Use linear skinning to create editable Layout bones")
    if skin["sharpness"] or skin["threshold"]:
        raise LinkError("Bake the skin's weight settings before creating Layout bones")
    counts = [0] * len(mesh["points"])
    maps = {}
    for entry in skin["joints"]:
        if entry["missing"] or not entry["enable"] or entry["kind"] != "joint":
            raise LinkError("The skin needs enabled joints without missing influences")
        if entry["influence"] != "linear":
            raise LinkError("Bake smooth influences before creating Layout bones")
        name = _name(entry["map"])
        if entry["joint"] in maps or name in maps.values():
            raise LinkError("Each joint needs its own weight map")
        values = mesh["weights"].get(name)
        if values is None:
            raise LinkError("Missing weight map " + name)
        for index, weight in values.items():
            if not 0 <= index < len(counts) or not 0. <= weight <= 1.:
                raise LinkError("Use point weights between zero and one in " + name)
            if weight > 0.:
                if struct.pack(">f", weight) == bytes(4):
                    raise LinkError("Some weights round to zero in LWO3. Adjust " + name)
                counts[index] += 1
        # Bind can leave an empty map for the terminal joint. Keep its
        # transform as a parent, never give it a distance-based influence.
        maps[entry["joint"]] = name if any(values.values()) else None
    if not counts or not all(counts):
        raise LinkError("Give each point at least one joint weight")
    if skin["limitSources"] and max(counts) > skin["maxSources"]:
        raise LinkError("Bake the skin's source limit before creating Layout bones")
    return maps, max(counts)


def _setup(anim):
    """Rest channels override the current pose, as in skin::setup_local."""
    if anim["rig"]:
        raise LinkError("Use forward kinematics without constraints or IK")
    transform, channels = anim["transform"], anim["channels"]
    if not anim["joint"] and any(c["curve"]["keys"] for c in channels.values()):
        raise LinkError("Use a stationary mesh and stationary skeleton parents")
    if any(anim["pivot"]["rotation"]) or any(anim["pivot"]["position"]):
        raise LinkError("Use zero pivots on the mesh, skeleton and their parents")
    if any(transform.get("shear", ZERO)):
        raise LinkError("A sheared bind transform cannot be a Layout bone")

    def rest(prefix, field):
        return [channels.get(prefix + "." + a, {}).get("rest", v)
                for a, v in zip("XYZ", transform[field])]

    if tuple(rest("scl", "scale")) != UNIT:
        raise LinkError("Use unit setup scale for the mesh, skeleton and their parents")
    pos, rot = rest("pos", "translation"), rest("rot", "rotation")
    order = transform.get("order") or ("ZXY" if transform.get("zxy") else "XYZ")
    matrix = IDENTITY
    for axis in order.upper():
        angles = [rot[i] if axis == a else 0. for i, a in enumerate("XYZ")]
        matrix = sampled._mul4(sampled._local(ZERO + (angles[1], angles[0], angles[2]) + UNIT),
                               matrix)
    for i, value in enumerate(pos):
        matrix[i][3] = value
    return matrix


def _world(host, parents, ids):
    cache = {None: IDENTITY}
    for item in ids:
        path = []
        while item not in cache:
            if item in path or item not in parents:
                raise LinkError("Check the skeleton and mesh parent chain")
            path.append(item)
            item = parents[item]
        for child in reversed(path):
            cache[child] = sampled._mul4(cache[parents[child]], _setup(host.anim_get(child)))
    return cache


def _inverse(m):
    """Inverse of a rigid transform."""
    return [[m[j][i] for j in range(3)] + [-sum(m[j][i] * m[j][3] for j in range(3))]
            for i in range(3)] + [[0., 0., 0., 1.]]


def _column(m, i):
    return [row[i] for row in m[:3]]


def _cross(a, b):
    return [a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0]]


def _unit(v):
    size = math.hypot(*v)
    if size <= AXIS_EPS:
        raise LinkError("Separate coincident joints before sending the skeleton")
    return [a / size for a in v]


def _bone_frame(m, child):
    """Aim Layout +Z at the first child and keep the joint's up direction.

    m has a reflected basis. A fresh cross product gives the bone a proper
    rotation without flipping its forward direction. A leaf has no native
    length. Its own +Z and the parent segment length give a visible handle.
    """
    p = _column(m, 3)
    vector = ([a-b for a, b in zip(_column(child, 3), p)] if child
              else _column(m, 2))
    z = _unit(vector)
    across = _cross(_column(m, 1), z)
    if math.hypot(*across) <= AXIS_EPS:
        across = _cross(_column(m, 0), z)
    x = _unit(across)
    y = _cross(z, x)
    return [list(row) for row in zip(x, y, z, p)] + [[0., 0., 0., 1.]]


def _angles(m):
    """Ry(heading) Rx(pitch) Rz(bank), including the two pitch poles."""
    horizontal = math.hypot(m[0][2], m[2][2])
    pitch = math.atan2(-m[1][2], horizontal)
    if horizontal <= AXIS_EPS:
        return math.atan2(-m[2][0], m[0][0]), pitch, 0.
    return math.atan2(m[0][2], m[2][2]), pitch, math.atan2(m[1][0], m[1][1])


def _bone(bone, parent, name, weight, length, local, first):
    pos, hpb = _column(local, 3), _angles(local)
    lines = ["AddBone %08X" % bone, "BoneName " + _name(name), "ShowBone 1 3",
             "BoneActive %d" % bool(weight), "BoneRestPosition " + " ".join(map(_number, pos)),
             "BoneRestDirection " + " ".join(_number(math.degrees(a)) for a in hpb),
             "BoneRestLength " + _number(length)]
    if weight:
        lines.extend(["BoneWeightMapName " + weight, "BoneWeightMapOnly 1", "BoneNormalization 1"])
    lines.extend(["BoneStrength 1", "ScaleBoneStrength 0", "BoneType 0", "BoneMotion", "NumChannels 9"])
    for slot, value in enumerate(tuple(pos) + hpb + UNIT):
        lines.extend(["Channel %d" % slot, "{ Envelope", "  1",
                      "  Key %s %s 0 0 0 0 0 0 0" % (_number(value), _number(first)),
                      "  Behaviors 1 1", "}"])
    return lines + ["RotationOrder 3", "ParentItem %08X" % parent]


def blocks(host, item, owner, *, first=0, mesh=None):
    """Return a new bone section for numeric LWSC object id owner.

    first is the key time in seconds. mesh, if supplied, is the result of
    host.mesh_get(item, data=True). Supply the matching base layer, never
    an evaluated export of the current pose.
    """
    if not FIRST_OBJECT <= owner <= FIRST_OBJECT + 0xffff:
        raise LinkError("Layout bone owners need a 16-bit object index")
    skin = host.query("operandi.skin.query", item=item)
    if mesh is None:
        mesh = host.mesh_get(item, data=True)
    weights, sources = _weights(skin, mesh)
    parents = {e["id"]: e["parent"] for e in host.items()}
    joints = {j["id"]: j for j in host.query("operandi.skel.query")["joints"]}
    if not set(weights) <= joints.keys() or len(weights) > BONE_COUNT:
        raise LinkError("Check missing joints or too many bones for one Layout object")
    roots = [i for i in weights if parents[i] not in weights]
    if len(roots) != 1 or parents[roots[0]] in joints or len(weights) < 2:
        raise LinkError("Use one connected skeleton with at least two joints")
    world = _world(host, parents, [item] + list(weights))
    # file_axes gives columns of the inverse turn. These are the rows of
    # the export turn. Layout also reflects Z.
    turn = [list(axis) + [0.] for axis in host.file_axes()] + [[0., 0., 0., 1.]]
    turn[2] = [-v for v in turn[2]]
    to_mesh = sampled._mul4(turn, _inverse(world[item]))
    raw = {i: sampled._mul4(to_mesh, world[i]) for i in weights}
    frames, ids = {}, {}
    lines = ["BoneFalloffType 5", "FasterBones 1", "BoneMode 2", "NumLimitedBones %d" % max(4, sources)]
    todo = list(roots)
    while todo:
        i = todo.pop()
        parent, child = parents[i], joints[i]["firstChild"]
        if any(k not in weights for k in joints[i]["children"]):
            raise LinkError("Include every child in the bound skeleton")
        frames[i] = _bone_frame(raw[i], raw.get(child))
        other = child if child is not None else parent
        length = math.dist(_column(raw[i], 3), _column(raw[other], 3))
        local = sampled._mul4(_inverse(frames.get(parent, IDENTITY)), frames[i])
        ids[i] = 0x40000000 | (len(ids) << 16) | (owner - FIRST_OBJECT)
        lines.extend(_bone(ids[i], ids.get(parent, owner), joints[i]["name"],
                           weights[i], length, local, first))
        todo.extend(reversed(joints[i]["children"]))
    if ids.keys() != weights.keys():
        raise LinkError("Missing skeleton branch")
    lines.extend(["EndBones", "Plugin MeshDeformerHandler 2 _Bones", "EndPlugin"])
    return "\n".join(lines) + "\n"


def verify_weights(host, item, mesh, path, layer):
    """An editable binding needs the exact named weights on the same points."""
    saved = host.file_meshes(path)["meshes"][layer - 1]
    skin = host.query("operandi.skin.query", item=item)
    names, _ = _weights(skin, mesh)
    for name in filter(None, names.values()):
        expected = mesh["weights"][name]
        found = saved.get("weights", {}).get(name)
        if found is None or any(struct.pack(">f", expected.get(i, 0.)) != struct.pack(">f", found.get(i, 0.))
                                for i in expected.keys() | found.keys()):
            raise LinkError("The exported skin weights differ for " + name)


def insert(scene, owner, section):
    """Only for a freshly generated LWSC 8. Insert the bones directly
    after this mesh's placement, before any next item or global settings."""
    lines = scene.splitlines(True)
    starts = [n for n, line in enumerate(lines) if line.startswith(b"LoadObjectLayer ")
              and int(line.split()[2], 16) == owner]
    if len(starts) != 1 or any(line.startswith(b"AddBone ") for line in lines):
        raise LinkError("Cannot identify a unique new skeleton owner")
    start = starts[0] + 1
    end = next((n for n in range(start, len(lines)) if not lines[n].strip()), None)
    if end is None or not any(line.startswith(b"ObjectMotion") for line in lines[start:end]):
        raise LinkError("Cannot verify the new owner's motion section")
    lines.insert(end, section.encode("utf-8"))
    return b"".join(lines)
