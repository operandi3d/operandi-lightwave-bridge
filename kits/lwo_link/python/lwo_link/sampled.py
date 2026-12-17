"""Import Sampled Rig: a Layout shot plus the skeleton recording that
Layout's OperandiSampleRig.py saved beside it.

Operandi's own scene import brings in the shot; this module checks the
recording against that exact shot and its object files, then replaces the
recorded skeleton's motion with one linear key per joint, channel and
whole frame. The recording supplies numbers only: no path in it is ever
followed, and a recording that doesn't cover the whole skeleton is
refused before anything is imported.
"""
import json
import math
import os

from . import files, lwo3, shot as shotfile
from .lwo3 import LinkError

# One foreground import. The capture helper enforces these same limits:
# 64k poses yield at most 576k scalar keys, independent of file size.
MAX_FRAMES = 10000
MAX_JOINTS = 512
MAX_POSES = 64000
MAX_JSON = 16 << 20
MAX_SHOT = 64 << 20
# SDK rest data can have single-precision rounding in metres or radians.
REST_EPS = 1e-6
F32_MAX = 3.4028234663852886e38
DIFFERENT = "The sampled rig and this shot or its object files do not match"
INCOMPLETE = "The capture must contain every bone and every whole frame exactly once"
ITEM_TAG = "LWS.ITEM.v1"
SHOT_TAG = "LWS.SHOT.v1"
TRANSFORM = ("pos.X", "pos.Y", "pos.Z", "rot.X", "rot.Y", "rot.Z", "scl.X", "scl.Y", "scl.Z")
CAPTURE = ("version", "scene_sha256", "objects", "owner", "first", "last", "fps", "joints")


# -- the recording ----------------------------------------------------------------

def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_capture(data, shot_bytes):
    try:
        c = json.loads(data.decode("ascii"))
    except (ValueError, UnicodeDecodeError) as e:
        raise LinkError("Cannot read the sampled skeleton file. %s" % e)
    if not isinstance(c, dict) or set(c) != set(CAPTURE):
        raise LinkError("Cannot read the sampled skeleton file")
    if c["version"] != 1:
        raise LinkError("Unsupported sampled skeleton version")
    if c["scene_sha256"] != lwo3.digest(shot_bytes):
        raise LinkError(DIFFERENT)
    if not (_int(c["first"]) and _int(c["last"]) and _int(c["owner"]) and _number(c["fps"])):
        raise LinkError("Cannot read the sampled skeleton file")
    frames = c["last"] - c["first"] + 1
    if not 1 <= frames <= MAX_FRAMES:
        raise LinkError("A sampled skeleton needs 1 to 10,000 frames")
    joints = c["joints"]
    if not isinstance(joints, list) or not 1 <= len(joints) <= MAX_JOINTS \
            or len(joints) * frames > MAX_POSES:
        raise LinkError("Limit a sampled rig to 512 joints and 64,000 joint poses")
    for o in c["objects"] if isinstance(c["objects"], list) else [None]:
        if not isinstance(o, dict) or set(o) != {"id", "sha256"} or not _int(o["id"]):
            raise LinkError("Cannot read the sampled skeleton file")
    for j in joints:
        if (not isinstance(j, dict) or set(j) != {"id", "parent", "rest", "keys"}
                or not _int(j["id"]) or not _int(j["parent"])
                or not isinstance(j["rest"], list) or len(j["rest"]) != 7
                or not all(_number(v) for v in j["rest"])
                or not isinstance(j["keys"], list)):
            raise LinkError("Cannot read the sampled skeleton file")
        if len(j["keys"]) != frames:
            raise LinkError(INCOMPLETE)
        for pose in j["keys"]:
            if (not isinstance(pose, list) or len(pose) != 9
                    or not all(_number(v) and math.isfinite(v) and abs(v) <= F32_MAX
                               for v in pose)
                    or any(s <= 0 for s in pose[6:])):
                raise LinkError("Invalid sampled transform or non-positive joint scale")
    return c


# -- the shot ------------------------------------------------------------------------

def _hex_id(word):
    try:
        text = word.decode("ascii")
        if len(text) != 8:
            raise ValueError
        return int(text, 16)
    except (UnicodeDecodeError, ValueError):
        raise LinkError(shotfile.MALFORMED)


def driven_item(word, value):
    """Whether a line hands an item's motion to a controller, so the
    recording can't be the whole story of its world pose."""
    if word in (b"GoalItem", b"GoalObject", b"TargetItem", b"TargetObject", b"SplineControl"):
        return value not in (b"0", b"00000000")
    if word in (b"FullTimeIK", b"SplineFlags"):
        return value != b"0"
    if word == b"Plugin":
        return shotfile._token(value)[0] in (b"ItemMotionHandler", b"ChannelHandler")
    return word.endswith(b"Controller") and value != b"0"


class Shot(object):
    """What the import check needs from a saved Layout 2025 shot: its
    timing, the object files it loads, and its skeletons."""

    def __init__(self, data, scene_dir):
        if b"\0" in data:
            raise LinkError(shotfile.MALFORMED)
        lines = data.splitlines()
        if len(lines) < 2 or lines[0].strip() != b"LWSC" or lines[1].strip() != b"8":
            raise LinkError(shotfile.MALFORMED)
        self.timing = {}
        self.objects = {}      # object id -> file digest
        self.bones = {}        # bone id -> {"owner", "parent", "length"}
        self.driven = set()
        owner, current = None, None
        depth, plugin = 0, False
        for line in lines[2:]:
            word, rest = shotfile._token(line.strip())
            if plugin:
                plugin = word != b"EndPlugin"
                continue
            if word == b"{":
                depth += 1
                continue
            if word == b"}":
                depth -= 1
                continue
            if depth:
                continue
            if current is not None and driven_item(word, rest):
                self.driven.add(current)
            if word == b"Plugin":
                plugin = True
            elif word in (b"FirstFrame", b"LastFrame", b"FramesPerSecond"):
                if word in self.timing:
                    raise LinkError(shotfile.MALFORMED)
                try:
                    self.timing[word] = (int(rest) if word != b"FramesPerSecond"
                                         else float(rest))
                except ValueError:
                    raise LinkError(shotfile.MALFORMED)
            elif word == b"LoadObjectLayer":
                _, tail = shotfile._token(rest)
                id_word, path = shotfile._token(tail)
                owner = current = _hex_id(id_word)
                ref = shotfile._reference(scene_dir, path, 0, "")
                if not os.path.isfile(ref.path):
                    raise LinkError("Missing object file %s" % ref.path)
                with open(ref.path, "rb") as f:
                    self.objects[owner] = lwo3.digest(f.read())
            elif word == b"AddNullObject":
                owner = current = _hex_id(shotfile._token(rest)[0])
            elif word.startswith(b"LoadObject"):
                raise LinkError(shotfile.MALFORMED)
            elif word in (b"AddLight", b"AddCamera"):
                owner, current = None, _hex_id(shotfile._token(rest)[0])
            elif word == b"AddBone":
                if owner is None:
                    raise LinkError("A LightWave skeleton needs an object")
                current = _hex_id(shotfile._token(rest)[0])
                self.bones[current] = {"owner": owner, "parent": None, "length": None}
            elif word == b"EndBones":
                current = owner
            elif current in self.bones and word in (b"ParentItem", b"ParentObject"):
                self.bones[current]["parent"] = _hex_id(shotfile._token(rest)[0])
            elif current in self.bones and word == b"BoneRestLength":
                try:
                    self.bones[current]["length"] = float(rest)
                except ValueError:
                    raise LinkError(shotfile.MALFORMED)
        if depth or plugin:
            raise LinkError(shotfile.MALFORMED)
        if len(self.timing) != 3:
            raise LinkError("Missing shot timing")


def validate(capture, shot):
    first, last, fps = (shot.timing[b"FirstFrame"], shot.timing[b"LastFrame"],
                        shot.timing[b"FramesPerSecond"])
    # Compare the two saved numbers, allowing only the rounding from the
    # independent JSON and scene-file decimal parsers.
    if (first, last) != (capture["first"], capture["last"]) or \
            not math.isfinite(capture["fps"]) or \
            abs(capture["fps"] - fps) > 4 * 2.220446049250313e-16 * fps:
        raise LinkError("The sampled frame range or rate differs from the shot")
    if capture["owner"] not in shot.objects:
        raise LinkError("The sampled skeleton must belong to a loaded object")
    objects = dict(shot.objects)
    for o in capture["objects"]:
        if objects.pop(o["id"], None) != o["sha256"]:
            raise LinkError(DIFFERENT)
    if objects:
        raise LinkError(DIFFERENT)
    expected = {id for id, b in shot.bones.items() if b["owner"] == capture["owner"]}
    seen = set()
    for j in capture["joints"]:
        if j["id"] not in expected or j["id"] in seen:
            raise LinkError(INCOMPLETE)
        seen.add(j["id"])
        bone = shot.bones[j["id"]]
        if bone["parent"] != j["parent"] or bone["length"] is None \
                or not close(j["rest"][6], bone["length"]):
            raise LinkError(DIFFERENT)
    if seen != expected:
        raise LinkError(INCOMPLETE)
    check_transforms(capture)


def close(a, b):
    return math.isfinite(a) and abs(a - b) <= REST_EPS * max(abs(b), 1.0)


# -- transform range check -----------------------------------------------------------

def _local(pose):
    """Scale, then Ry(h) Rx(p) Rz(b), then the move, as a 4x4 row list."""
    x, y, z, h, p, b, sx, sy, sz = pose
    ch, sh, cp, sp, cb, sb = (math.cos(h), math.sin(h), math.cos(p), math.sin(p),
                              math.cos(b), math.sin(b))
    ry = [[ch, 0, sh], [0, 1, 0], [-sh, 0, ch]]
    rx = [[1, 0, 0], [0, cp, -sp], [0, sp, cp]]
    rz = [[cb, -sb, 0], [sb, cb, 0], [0, 0, 1]]
    r = _mul3(_mul3(ry, rx), rz)
    s = (sx, sy, sz)
    return [[r[i][0] * s[0], r[i][1] * s[1], r[i][2] * s[2], (x, y, z)[i]]
            for i in range(3)] + [[0.0, 0.0, 0.0, 1.0]]


def _mul3(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _mul4(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _usable(m):
    """Finite in single precision, invertible, and so is its inverse."""
    if not all(math.isfinite(v) and abs(v) <= F32_MAX for row in m for v in row):
        return False
    a = [row[:3] for row in m[:3]]
    det = (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
           - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
           + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    if det == 0 or not math.isfinite(det):
        return False
    inv = [[(a[(j + 1) % 3][(i + 1) % 3] * a[(j + 2) % 3][(i + 2) % 3]
             - a[(j + 1) % 3][(i + 2) % 3] * a[(j + 2) % 3][(i + 1) % 3]) / det
            for j in range(3)] for i in range(3)]
    t = [m[i][3] for i in range(3)]
    back = [-sum(inv[i][k] * t[k] for k in range(3)) for i in range(3)]
    return all(math.isfinite(v) and abs(v) <= F32_MAX for row in inv for v in row) \
        and all(math.isfinite(v) and abs(v) <= F32_MAX for v in back)


def check_transforms(capture):
    """Individually finite scales can overflow or collapse when composed:
    check every frame in mesh space, not just the playhead."""
    children = {}
    for j in capture["joints"]:
        children.setdefault(j["parent"], []).append(j)
    identity = [[float(i == k) for k in range(4)] for i in range(4)]
    for frame in range(len(capture["joints"][0]["keys"])):
        todo = [(capture["owner"], identity)]
        while todo:
            id, parent = todo.pop()
            for j in children.get(id, []):
                m = _mul4(parent, _local(j["keys"][frame]))
                if not _usable(m):
                    raise LinkError("Sampled transform is out of range in mesh space")
                todo.append((j["id"], m))


# -- Operandi's axes -------------------------------------------------------------------

def channels(file_axes):
    """For each recorded component (x y z, heading pitch bank, scale x y
    z): Operandi's channel and the sign that turns a value into it.
    Layout is left-handed: its Z is the scene's -Z after Import's turn.
    Heading, pitch and bank turn about Y, X and Z; a reflection reverses a
    rotation's sense; scale keeps its sign."""
    cols = [list(file_axes[0]), list(file_axes[1]), [-v for v in file_axes[2]]]
    out = []
    for src in range(9):
        i = 1 if src == 3 else 0 if src == 4 else src % 3
        col = cols[i]
        j = max(range(3), key=lambda k: abs(col[k]))
        sign = col[j] if src < 3 else -col[j] if src < 6 else 1.0
        out.append((TRANSFORM[src // 3 * 3 + j], sign))
    return out


def frame_tick(frame, rate, ticks_per_second):
    """The first tick of `frame` at rate [num, den], rounded up."""
    n = frame * ticks_per_second * rate[1]
    d = max(rate[0], 1)
    return n // d + (1 if n % d else 0)


def curve(joint, src, sign, first, time):
    keys, last = [], None
    turn = 2 * math.pi
    for offset, pose in enumerate(joint["keys"]):
        value = sign * pose[src]
        if 3 <= src < 6 and last is not None:
            # The nearest equivalent angle across a wrap.
            value += round((last - value) / turn) * turn
        keys.append({"time": frame_tick(first + offset, time["rate"], time["ticks_per_second"]),
                     "value": value, "slope_in": "Linear", "slope_out": "Linear"})
        last = value
    return {"keys": keys}


# -- the import ------------------------------------------------------------------------

def _layout_ids(host, ids):
    out = {}
    for item in host.items():
        if item["id"] not in ids:
            continue
        value = (item.get("tags") or {}).get(ITEM_TAG)
        if value:
            try:
                out[json.loads(value)["layout"]] = item
            except (ValueError, KeyError, TypeError):
                pass
    return out


def run(host, shot_path, samples_path):
    source = files.checked(shot_path, "lws")
    samples = files.checked(samples_path, "json")
    if os.path.dirname(source) != os.path.dirname(samples):
        raise LinkError("Choose the sampled JSON beside its shot")
    for path, limit in ((samples, MAX_JSON), (source, MAX_SHOT)):
        if not os.path.isfile(path) or os.path.getsize(path) > limit:
            raise LinkError("Choose the saved shot and its sampled JSON file")
    batch = files.Batch()
    capture = parse_capture(batch.read(samples), batch.read(source))
    shot = Shot(batch.read(source), os.path.dirname(source))
    validate(capture, shot)
    return files.all_or_nothing(host, lambda: _grouped(host, source, capture, shot, batch))


def _grouped(host, *args):
    # One undo step, like any import.
    with host.undo_group("Import Sampled Rig"):
        return _import(host, *args)


def _import(host, source, capture, shot, batch):
    selected = [i["id"] for i in host.items() if i.get("selected")]
    new = set(host.import_file(source))
    batch.publish()  # the shot and recording didn't change while importing
    found = _layout_ids(host, new)
    axes = channels(host.file_axes())
    plan = []
    for j in capture["joints"]:
        item = found.get(j["id"])
        parent = found.get(j["parent"])
        if item is None or parent is None or item.get("parent") != parent["id"]:
            raise LinkError(DIFFERENT)
        anim = host.anim_get(item["id"])
        if not anim["joint"]:
            raise LinkError(DIFFERENT)
        for src in range(6):
            name, sign = axes[src]
            ch = anim["channels"].get(name)
            if ch is None:
                raise LinkError(INCOMPLETE)
            if not close(j["rest"][src] * sign, ch["rest"]):
                raise LinkError("The sampled bind pose differs from the source")
        plan.append((item["id"], j, anim))
    for id, j, anim in plan:
        written = {}
        for src in range(9):
            name, sign = axes[src]
            ch = anim["channels"].get(name)
            if ch is None:
                raise LinkError(INCOMPLETE)
            written[name] = {"rest": ch["rest"],
                             "curve": curve(j, src, sign, capture["first"], anim["time"])}
        # The import's own reconstructed solve for these joints goes; the
        # goals and the source's controls stay.
        host.anim_set(id, written, remove_rig=[p["id"] for p in anim["rig"]])
    # A sampled import is a new assembly: even a matching ID must never
    # let baked motion be sent back as the source's own keys.
    for item in host.items():
        if item["id"] in new:
            for kind in (ITEM_TAG, SHOT_TAG):
                if kind in (item.get("tags") or {}):
                    host.set_tag(item["id"], kind, "")
    host.select_items(selected)
    notes = []
    if capture["owner"] in shot.driven:
        notes.append("The recording contains local joint motion only. Source controllers "
                     "on the mesh can change the world pose")
    return ("Imported the shot and baked %d joints on frames %d through %d at %s fps. "
            "Linear interpolation uses the nearest angle between poses. Original controls "
            "remain in the shot. %s" % (len(capture["joints"]), capture["first"],
                                        capture["last"], capture["fps"], ". ".join(notes)))
