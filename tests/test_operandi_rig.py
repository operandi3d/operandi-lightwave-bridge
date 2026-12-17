"""Create, key and update a generated two-joint arm through the real kit commands."""
import unittest

from host_recipe import HOST, run_recipe

CREATE = """
import math
from lwo_link import lwo3, new_scene, rig
mesh = op.create_item("mesh", name="Arm")
points = [(x, y, z) for x in (0., .8, 1., 1.2, 2.)
          for y, z in ((-.1, -.1), (.1, -.1), (.1, .1), (-.1, .1))]
faces = [[3, 2, 1, 0], [16, 17, 18, 19]]
faces.extend([i+j, i+(j+1)%4, i+4+(j+1)%4, i+4+j]
             for i in range(0, 16, 4) for j in range(4))
op.mesh_set(points, faces, item=mesh, morphs={"Swelling": {9: (0., .05, 0.)}})
op.run("operandi.anim.setup", on=True)
op.run("operandi.skel.add", position="0,0,0", name="Upper")
shoulder = op.query("operandi.skel.query")["joints"][-1]["id"]
op.run("operandi.skel.add", position="1,0,0", name="Lower", parent=shoulder)
elbow = op.query("operandi.skel.query", root=shoulder)["joints"][1]["id"]
terminal = op.anim_get(elbow)["transform"]
terminal["rotation"] = [0.] * 3
op.anim_set(elbow, transform=terminal)
op.run("operandi.skin.bind", items=mesh, root=shoulder, type="distance")
op.run("operandi.skin.set", item=mesh, interpolation="linear")
skin = op.query("operandi.skin.query", item=mesh)
upper, lower = [entry["map"] for entry in skin["joints"]]
def weights(row):
    return {i: row[i//4] for i in range(len(points)) if row[i//4]}
op.mesh_set(points, item=mesh, weights={upper: weights([1., .8, .5, .2, 0.]),
                                       lower: weights([0., .2, .5, .8, 1.])})
op.run("operandi.anim.setup", on=False)
obj = root / "Arm.lwo"
op.select_items([mesh])
shot = root / "Arm.lws"
before = op.history()
assert "Editable skeleton" in new_scene.run(op, "sceneCheck", str(shot), "2")
assert op.history() == before and not obj.exists() and not shot.exists()
new_scene.run(op, "sceneCancel", str(shot), "2")
try:
    new_scene.run(op, "sceneWrite", str(shot), "2")
    raise AssertionError("Should not write a cancelled review")
except link.LinkError:
    pass
assert not obj.exists() and not shot.exists() and not op.tag(mesh, link.TAG)
new_scene.run(op, "sceneCheck", str(shot), "2")
new_scene.run(op, "sceneWrite", str(shot), "2")
assert obj.read_bytes()[8:12] == b"LWO3"
assert set(op.file_meshes(obj)["meshes"][0]["weights"]) == {upper, lower}
original_scene = shot.read_bytes()
assert original_scene.startswith(b"LWSC\\n8\\n")
bones = rig.blocks(op, mesh, 0x10000000)
assert bones.encode() in original_scene and original_scene.count(b"AddBone ") == 2
record = link.Link.from_json(op.tag(mesh, link.TAG))
assert Path(record.shot) == shot and Path(record.object) == obj
op.undo()
assert not op.tag(mesh, link.TAG) and obj.exists() and shot.exists()
op.redo()
assert op.tag(mesh, link.TAG) == record.to_json()
ticks = op.anim_get(elbow)["time"]["ticks_per_second"]
keys = [{"time": 0, "value": 0.}, {"time": ticks//2, "value": -math.pi/2}]
op.anim_set(elbow, channels={"rot.X": {"rest": 0., "curve": {"keys": keys}}})
op.run("operandi.time.set", frame=12)
before = op.history()
assert rig.blocks(op, mesh, 0x10000000) == bones
assert op.history() == before
assert op.mesh_get(mesh)["points"][16][1] < 0.
def point(index):
    return op.query("operandi.skin.query", item=mesh, vertex=index, time=.5)["position"]
assert math.dist(point(8), [1.05, -.05, -.1]) < 1e-6
assert math.dist(point(16), [1.1, 1., -.1]) < 1e-6
# Keep the reference pose from every point on the original model.
def positions(t):
    return [op.query("operandi.skin.query", item=mesh, vertex=i, time=t)["position"]
            for i in range(len(points))]
(root / "poses.json").write_text(json.dumps([positions(t) for t in (0., .25, .5)]))
# Simulate a saved pitch key on the new lower bone in Layout.
upper, lower = bones.split("AddBone 40010000")
opening, rest = lower.split("Channel 4\\n")
closing = rest.split("Channel 5\\n")[1]
pitch = ("Channel 4\\n{ Envelope\\n  2\\n  Key 0 0 3 0 0 0 0 0 0\\n"
         "  Key -1.5707963267948966 0.5 3 0 0 0 0 0 0\\n  Behaviors 1 1\\n}\\n")
keyed = upper + "AddBone 40010000" + opening + pitch + "Channel 5\\n" + closing
scene = original_scene.replace(bones.encode(), keyed.encode())
(root / "Keyed.lws").write_bytes(scene)
original = obj.read_bytes()
try:
    link.run(op, "status")
    raise AssertionError("Should not send the posed mesh")
except link.LinkError as exc:
    assert "base mesh" in str(exc), str(exc)
op.run("operandi.time.set", frame=0)
link.run(op, "reconnect", shot_path=str(root / "Keyed.lws"))
before = op.tag(mesh, link.TAG)
for i in range(16, 20):
    x, y, z = points[i]
    points[i] = (x+.3, 1.8*y, 1.8*z)
op.mesh_set(points, item=mesh)
link.run(op, "status")
link.run(op, "send")
after = op.tag(mesh, link.TAG)
sent = link.Link.from_json(after)
assert Path(sent.shot).read_bytes() == scene.replace(b"Arm.lwo", Path(sent.object).name.encode())
assert obj.read_bytes() == original and (root / "Keyed.lws").read_bytes() == scene
baseline = lwo3.inspect(original)
updated = lwo3.inspect(Path(sent.object).read_bytes())
assert [key for key in baseline if baseline[key] != updated[key]] == ["geometry"]
op.undo()
assert op.tag(mesh, link.TAG) == before
op.redo()
assert op.tag(mesh, link.TAG) == after
(root / "link.json").write_text(after)
"""

IMPORT = """
op.import_file(root / "Keyed.lws")
"""

READ = """
import math
record = link.Link.from_json((root / "link.json").read_text())
assert op.tag(record.ids[0], link.TAG) == record.to_json()
new = [entry for entry in op.items() if "LWS.ITEM.v1" in entry["tags"]]
mesh, = [e["id"] for e in new if e["kind"] == "mesh"]
ids = {e["id"] for e in new}
joints = [j for j in op.query("operandi.skel.query")["joints"] if j["id"] in ids]
assert len(joints) == 2 and joints[1]["parent"] == joints[0]["id"]
skin = op.query("operandi.skin.query", item=mesh)
# Importing beside the original arm gives duplicate joint names a suffix.
assert [entry["map"] for entry in skin["joints"]] == [joint["name"] for joint in joints]
assert "Swelling" in op.mesh_get(mesh, data=True)["morphs"]
poses = json.loads((root / "poses.json").read_text())
for t, positions in zip((0., .25, .5), poses):
    for index, expected in enumerate(positions):
        point = op.query("operandi.skin.query", item=mesh, vertex=index, time=t)
        assert math.dist(point["position"], expected) < 1e-6, point
"""


@unittest.skipUnless(HOST, "Set OPERANDI_MCP to a Python-enabled Operandi host with LWSC 8")
class EditorRigTests(unittest.TestCase):
    def test_native_elbow_to_editable_layout_bones(self):
        run_recipe(self, CREATE, IMPORT + READ, "scene_save", "scene_load", READ)
