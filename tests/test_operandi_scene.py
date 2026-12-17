"""Generated parented model and deformation on a native LWSC 8 host."""
import unittest

from host_recipe import HOST, run_recipe


INSTANCES = """
from lwo_link import new_scene
item = op.create_item("mesh", name="Source")
op.mesh_set([(0., 0., 0.), (1., 0., 0.), (0., 1., 0.)], [[0, 1, 2]], item=item)
instance, = op.put_items([dict(name="Copy", instance_of=item, position=[3., 0., 0.])])
cloud = op.create_item("mesh", name="Cloud")
op.cloud_set([(3, 0, 0), (4, 0, 0)], item=cloud)
rep = op.create_item("replicator", name="Instancer")
empty = op.create_item("replicator", name="Empty")
op.run("operandi.replicator.set", item=rep, settings={"point_source": cloud, "prototype": item})
scene = root / "Refused.lws"
for extra, reason in [(instance, "instance"), (rep, "2 instanced copies"), (empty, "instancers")]:
    op.select_items([item, extra])
    history = op.history()
    try:
        new_scene.run(op, "sceneCheck", str(scene), "0")
        raise AssertionError("Cannot silently expand or omit copies")
    except link.LinkError as exc:
        assert reason in str(exc), str(exc)
    assert not scene.exists() and history == op.history()
op.select_items([item])
assert "Source" in new_scene.run(op, "sceneCheck", str(scene), "0")
"""

GUARDED_BAKE = """
from lwo_link import new_scene
item = op.create_item("mesh", name="Model")
op.mesh_set([(0., 0., 0.), (1., 0., 0.), (0., 1., 0.)], [[0, 1, 2]], item=item)
other = op.create_item("mesh", name="Other")
op.run("operandi.time.settings", fps=24, start=0, end=12)
op.set_time(5)
op.run("operandi.key.set", channels=f"{other}:pos.X")
op.run("operandi.key.autoKey", mode="off")
op.run("transform.channel", item=other, name="pos.X", value=4.)
op.run("operandi.time.keyTime", frame=9)
op.select_items([item])
scene = root / "Bake.lws"
def state():
    info = op.query("operandi.anim.query", item=item)
    x = op.anim_get(other)["transform"]["translation"][0]
    return info["frame"], info["keyTime"], info["pending"], x, op.history()
before = state()
assert before[:4] == (5., 9., [f"{other}:pos.X"], 4.)
try:
    new_scene.run(op, "sceneCheck", str(scene), "3")
    raise AssertionError("Cannot bake with pending key edits elsewhere in the document")
except link.LinkError as exc:
    assert "pending key edits" in str(exc)
assert state() == before and not scene.exists()
op.run("operandi.key.discard")
before = state()
assert before[:4] == (5., 9., [], 0.)
assert "Baked motion" in new_scene.run(op, "sceneCheck", str(scene), "3")
assert state() == before and not scene.exists()
op.run("operandi.time.settings", snap=False)
op.run("operandi.time.keyTime", frame=7.125)
op.run("operandi.time.settings", snap=True)
before = state()
assert before[1] == 7.125
try:
    new_scene.run(op, "sceneWrite", str(scene), "3")
    raise AssertionError("Cannot round a subframe key time")
except link.LinkError as exc:
    assert "Time Snap" in str(exc), str(exc)
assert state() == before and not scene.exists()
op.run("operandi.time.settings", fps=31)
op.set_time(5)
op.run("operandi.time.keyTime", frame=7)
before = state()
assert "Baked motion" in new_scene.run(op, "sceneCheck", str(scene), "3")
assert state() == before
"""

ASSEMBLY = """
from lwo_link import new_scene

child = op.create_item('mesh', name='Wheel two', position=(.5,.3,-.25), rotation=(.2,.4,.3), scale=(.9,1.1,1.2))
parent = op.create_item('mesh', name='Chassis one', position=(1.5,.4,1.2), rotation=(.35,.4,-.1), scale=(1.2,1.2,1.2))
op.run('item.parent', item=child, parent=parent, keep_position=False)
p = [(-.4,-.3,.1),(.35,-.2,0),(.33,.35,.15),(-.35,.25,0)]
q = [(-.6,-.45,-.05),(.58,-.45,-.1),(.62,.4,0),(-.52,.44,0),(.06,.02,.3)]
op.mesh_set(p, [[0,1,2],[0,2,3]], item=child, morphs={'Morph':{1:(0,0,.5),2:(0,0,.7)}})
op.mesh_set(q, [[0,1,4],[1,2,4],[2,3,4],[3,0,4]], item=parent)
cam = op.create_item('camera', name='Fixture Camera', position=(2.42,1.15,5))
light = op.create_item('light.point', name='Fixture Light', position=(1,2.5,3))
op.run('operandi.time.settings',start=3,end=7,fps=24)
for f, x, y in ((3,1.5,.3),(7,2.5,.9)):
    op.set_time(f)
    op.set_channel(child,'pos.Y',y)
    op.set_key(child,'pos.Y')
    op.set_channel(parent,'pos.X',x)
    op.set_key(parent,'pos.X')
op.set_time(5)


op.select_items([child, cam, light])
scene = root / "Assembly.lws"
report = new_scene.run(op, "sceneCheck", str(scene), "0")
assert "Chassis one" in report and "Wheel two" in report
assert not scene.exists() and not scene.with_suffix(".lwo").exists()
new_scene.run(op, "sceneWrite", str(scene), "0")
tag = op.tag(child, link.TAG)
assert op.tag(parent, link.TAG) == tag
record = link.Link.from_json(tag)
assert record.ids == [child, parent]
assert record.targets == ["10000000:1", "10000001:2"]
assert Path(record.object).read_bytes()[8:12] == b"LWO3"
assert Path(record.shot) == scene
assert b"ParentItem 10000001" in scene.read_bytes()
assert b"CameraName Fixture Camera" in scene.read_bytes()
assert b"LightName Fixture Light" in scene.read_bytes()
op.undo()
assert not op.tag(child, link.TAG) and not op.tag(parent, link.TAG)
assert scene.exists()
op.redo()
assert op.tag(child, link.TAG) == op.tag(parent, link.TAG) == tag
(root / "tag.json").write_text(tag)
"""

DEFORM = """
from lwo_link import new_scene
by_name = {item["name"]:item["id"] for item in op.items()}
child, parent = by_name["Wheel two"], by_name["Chassis one"]
op.select_items([child])
op.run("meshop.create", type="deform.morphInfluence.item")
driver = op.create_item("locator", name="Deformation control")
op.run("operandi.rig.linkAdd", driven=f"{child}:op1.strength", driver=f"{driver}:pos.X")
for frame, value in [(3,0.),(7,1.)]:
    op.set_time(frame)
    op.set_channel(driver, "pos.X", value)
    op.set_key(driver, "pos.X")
op.run("operandi.time.settings", snap=False)
op.run("operandi.time.set", time=5.5/24)

tag = (root / "tag.json").read_text()
assert op.tag(child, link.TAG) == op.tag(parent, link.TAG) == tag
op.select_items([child])
try:
    link.run(op, "status")
    raise AssertionError("A deformed pose must not update the linked model")
except link.LinkError as exc:
    assert "base mesh" in str(exc), str(exc)

op.select_items([child, by_name["Fixture Camera"], by_name["Fixture Light"]])
before = op.anim_get(child)["time"]
history = op.history()
for name, mode in [("Frozen", "1"), ("Wheel", "3")]:
    scene = root / (name + ".lws")
    new_scene.run(op, "sceneCheck", str(scene), mode)
    assert not scene.exists()
    assert op.anim_get(child)["time"] == before
    new_scene.run(op, "sceneWrite", str(scene), mode)
    assert scene.exists()
    assert op.tag(child, link.TAG) == op.tag(parent, link.TAG) == tag
    assert op.anim_get(child)["time"] == before
assert op.history() == history
snapshot = op.scene_snapshot(geometry=[child], matrices="none")["meshes"]
expected = next(m["points"] for m in snapshot if m["id"] == child)
frozen = op.file_meshes(root / "Frozen.lwo")["meshes"][0]["points"]
assert len(frozen) == len(expected)
assert all(abs(a-b) < 1e-6 for p,q in zip(frozen, expected) for a,b in zip(p,q))
assert abs(frozen[1][2]) > 0.1 and op.mesh_get(child)["points"][1][2] == 0.
import struct
manifest = json.loads((root / "Wheel.json").read_text())
assert (manifest["first"], manifest["last"], manifest["fps"]) == (3, 7, 24)
assert len(manifest["caches"]) == 2
assert manifest["replay_percent"] == 100
assert manifest["caches"][0]["layout_item"] == "10000000:1"
data = (root / manifest["caches"][0]["file"]).read_bytes()
assert len(data) == 268 and struct.unpack_from(">II", data) == (5, 4)
shots = root / "Render.lws"
assert "5 numbered" in new_scene.run(op, "sceneCheck", str(shots), "4")
new_scene.run(op, "sceneWrite", str(shots), "4")
assert op.history() == history and op.anim_get(child)["time"] == before
assert op.tag(child, link.TAG) == tag and op.tag(parent, link.TAG) == tag
for frame in range(3,8):
    entries = op.scene_snapshot(geometry=[child], time=frame/24, matrices="none")["meshes"]
    points = next(m["points"] for m in entries if m["id"] == child)
    expected = b"".join(struct.pack(">fff", x, y, -z) for x, y, z in points)
    start = 28 + (frame-3)*48
    assert data[start:start+48] == expected, frame
    path = root / f"Render-{frame:04d}.lws"
    lines = path.read_text().splitlines()
    for field in ["FirstFrame", "LastFrame", "PreviewFirstFrame", "PreviewLastFrame", "CurrentFrame"]:
        assert f"{field} {frame}" in lines
    saved = op.file_meshes(path.with_suffix(".lwo"))["meshes"][0]
    assert all(abs(x-y) < 1e-6 for a,b in zip(saved["points"],points) for x,y in zip(a,b))
    if frame in (3, 5, 7):
        assert abs(points[1][2] - (frame-3)/8) < 1e-6

def assert_lws_parented_placement(op, path, parent_id, child_id, frames, fps):
    '''Compare the evaluated LWS import with the source at each fixture frame.

    This adds the exported items to the current test document. Use after
    assertions that depend on the current scene selection or item count.
    '''
    frames = tuple(frames)
    originals = {item["id"]: item for item in op.items()}
    parent_name, child_name = (originals[item]["name"] for item in (parent_id, child_id))
    assert parent_name != child_name
    assert originals[child_id]["parent"] == parent_id

    def worlds(ids, frame):
        snapshot = op.scene_snapshot(geometry=ids, time=frame / fps, matrices="none")
        return {mesh["id"]: mesh["world"] for mesh in snapshot["meshes"] if mesh["id"] in ids}

    source_ids = (parent_id, child_id)
    before = [worlds(source_ids, frame) for frame in frames]
    source_file_ids = {item["name"]: item["id"] for item in op.file_items(path)["items"]}
    imported = set(op.import_file(path))
    by_file_id = {
        json.loads(item["tags"]["LWS.ITEM.v1"])["native"]: item
        for item in op.items() if item["id"] in imported
    }
    parent, child = (by_file_id[source_file_ids[name]] for name in (parent_name, child_name))
    assert child["parent"] == parent["id"]
    new_ids = (parent["id"], child["id"])
    for frame, original in zip(frames, before, strict=True):
        reopened = worlds(new_ids, frame)
        for old_id, new_id in zip(source_ids, new_ids, strict=True):
            error = max(abs(a - b) for col_a, col_b in zip(original[old_id], reopened[new_id], strict=True)
                        for a, b in zip(col_a, col_b, strict=True))
            assert error < 1e-8, (originals[old_id]["name"], frame, error)

assert_lws_parented_placement(op, root / "Wheel.lws", parent, child, range(3, 8), 24)
"""


@unittest.skipUnless(HOST, "Set OPERANDI_MCP to a Python-enabled host with LWSC 8 and MDD")
class NativeSceneTests(unittest.TestCase):
    def test_instances_and_replicators_reported_as_meshes(self):
        run_recipe(self, INSTANCES)

    def test_link_reopen_freeze_and_bake_a_parented_mesh(self):
        run_recipe(self, ASSEMBLY, "scene_save", "scene_load", DEFORM)

    def test_unselected_animation_edits_and_key_time_survive(self):
        run_recipe(self, GUARDED_BAKE)
