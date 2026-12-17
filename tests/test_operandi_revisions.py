"""Optional real editor test. Set OPERANDI_MCP to a Python-enabled host binary."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HOST = os.environ.get("OPERANDI_MCP")
KIT = Path(__file__).resolve().parents[1] / "kits" / "lwo_link" / "python"

UPDATE = """
points = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
faces = [[0, 1, 2, 3]]
shot = root / "Stage.lws"
initial = (b"LWSC\\n8\\nLoadObjectLayer 1 10000000 Base.lwo\\n"
           b"LoadObjectLayer 1 10000001 Hat.lwo\\n")
shot.write_bytes(initial)
ids = []

def model(item, points, faces):
    uvs = [[points[i][:2] for i in face] for face in faces]
    op.mesh_set(points, faces, item=item, uvs={"Atlas": uvs}, materials=["Paint"] * len(faces))

for name in ("Base", "Hat"):
    item = op.create_item("mesh", name=name)
    ids.append(item)
    op.select_items([item])
    model(item, points, faces)
    link.run(op, "create", file=str(root / (name + ".lwo")))
    link.run(op, "reconnect", shot_path=str(shot))

op.select_items(ids)
model(ids[0], points + [(.5, .5, .25)], [[0,1,4], [1,2,4], [2,3,4], [3,0,4]])
op.mesh_set([(x * 2, y, z) for x, y, z in points], item=ids[1])
before = tags()
# A failure writing the second link must also undo the first native tag
# and remove this send's fresh copies, leaving the artist's edits alone.
save = link.save
def interrupted(host, record):
    if record.ids == [ids[1]]:
        raise link.LinkError("interrupted")
    save(host, record)
link.save = interrupted
try:
    link.run(op, "status")
    link.run(op, "sendModel")
    raise AssertionError("Expected an interrupted update")
except link.LinkError as error:
    assert str(error) == "interrupted", str(error)
finally:
    link.save = save
assert tags() == before and not list(root.glob("*-op-*"))
link.run(op, "status")
link.run(op, "sendModel")
after = tags()
a, b = [link.Link.from_json(value) for value in after]
assert a.shot == b.shot and a.shot != str(shot) and shot.read_bytes() == initial
expected = initial.replace(b"Base.lwo", Path(a.object).as_posix().encode())
assert Path(a.shot).read_bytes() == expected.replace(b"Hat.lwo", Path(b.object).as_posix().encode())
mesh = op.file_meshes(a.object)["meshes"][0]
assert len(mesh["polygons"]) == 4 and len(mesh["uvs"]["Atlas"]) == 4
assert mesh["materials"] == ["Paint"] * 4
assert op.file_meshes(b.object)["meshes"][0]["points"][1][0] == 2.
op.undo()
assert tags() == before
op.redo()
assert tags() == after
(root / "tags.json").write_text(json.dumps(after))
"""

REOPEN = r"""
ids = [i["id"] for i in op.items() if link.TAG in (i.get("tags") or {})]
assert len(ids) == 2
assert tags() == json.loads((root / "tags.json").read_text())
assert link.run(op, "status").count("up to date") == 2
before = tags()
op.select_items([ids[0]])
saved = root / "Later.lws"
saved.write_bytes(Path(link.Link.from_json(before[0]).shot).read_bytes() + b"ZoomFactor 3\n")
link.run(op, "reconnect", shot_path=str(saved))
after = tags()
assert all(link.Link.from_json(value).shot == str(saved) for value in after)
op.undo()
assert tags() == before
op.redo()
assert tags() == after
"""

PAIRED = r"""
from lwo_link import lwo3, sync
ids = [i["id"] for i in op.items() if link.TAG in (i.get("tags") or {})]
op.select_items([ids[1]])
before = tags()
record = link.Link.from_json(before[1])
shot = Path(record.shot)
obj = Path(record.object)
watch = "a" * 32
invite = shot.with_name(shot.stem + "-watch-" + watch + ".lwobs")
info = dict(version=1, watch=watch, target="10000001", object_key=sync.key(str(obj)),
            shot_key=sync.key(str(shot)), object_sha=lwo3.digest(obj.read_bytes()),
            shot_sha=lwo3.digest(shot.read_bytes()))
invite.write_text(json.dumps(info))
sync.pair(op, str(invite))
token = "b" * 32
copy = obj.with_name(obj.stem + "-checkpoint-" + token + ".lwo")
copy.write_bytes(obj.read_bytes())
take = shot.with_name(shot.stem + "-checkpoint-" + token + ".lws")
take.write_bytes(shot.read_bytes().replace(obj.as_posix().encode(), copy.as_posix().encode()))
notice = dict(peer=json.loads(invite.with_suffix(".lwack").read_text()), events=3,
              checkpoint=token, object_sha=lwo3.digest(copy.read_bytes()),
              shot_sha=lwo3.digest(take.read_bytes()))
invite.with_suffix(".lwnote").write_text(json.dumps(notice))
points = op.mesh_get(ids[1])["points"]
points[1] = (3., 0., 0.)
op.mesh_set(points, item=ids[1])
sync.check(op)
sync.apply(op, "geometry", "", False)
base, hat = [link.Link.from_json(tag) for tag in tags()]
assert base.shot == hat.shot and hat.shot != str(shot)
assert b"ZoomFactor 3" in Path(hat.shot).read_bytes()
sync.rollback(op)
assert tags() == before and Path(hat.shot).exists() and Path(hat.object).exists()
assert op.mesh_get(ids[1])["points"][1][0] == 3.
sync.stop(op)
"""

ASSIGN = """
from lwo_link import lwo3
item = op.create_item("mesh", name="Two surfaces")
op.select_items([item])
points = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
faces = [[0, 1, 2], [2, 3, 0]]
op.mesh_set(points, faces, item=item, materials=["Gold", "Silver"])
path = root / "Surfaces.lwo"
link.run(op, "create", file=str(path))
original = path.read_bytes()
points[1] = (1.5, 0, 0)
op.mesh_set(points, faces, item=item, materials=["Silver", "Gold"])
assert "Send Surface Assignments" in link.run(op, "status")
link.run(op, "sendAssignments")
record = link.Link.from_json(op.tag(item, link.TAG))
after = Path(record.object).read_bytes()
assert original == path.read_bytes()
def unchanged(raw):
    return [c.raw for c in lwo3.read(raw[12:]) if c.id != b"PTAG"]
assert unchanged(original) == unchanged(after)
mesh = op.file_meshes(record.object)["meshes"][0]
assert mesh["materials"] == ["Silver", "Gold"] and mesh["points"][1][0] == 1.
assert "geometry (Operandi)" in link.run(op, "status")
link.run(op, "send")
record = link.Link.from_json(op.tag(item, link.TAG))
mesh = op.file_meshes(record.object)["meshes"][0]
assert mesh["points"][1][0] == 1.5 and mesh["materials"] == ["Silver", "Gold"]
"""


@unittest.skipUnless(HOST, "Set OPERANDI_MCP to check actual exports, undo and native reopen")
class EditorTests(unittest.TestCase):
    def test_two_real_meshes_and_a_native_save(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            setup = """
import sys, json
from pathlib import Path
import operandi as op
sys.dont_write_bytecode = True
sys.path.insert(0, %r)
from lwo_link import object_link as link
root = Path(%r)
def tags():
    return [op.tag(item, link.TAG) for item in ids]
""" % (str(KIT), str(root))
            scene = str(root / "Result.opscene")
            recipe = root / "test.json"
            recipe.write_text(json.dumps([
                {"tool": "python_run", "arguments": {"code": setup + UPDATE}},
                {"tool": "scene_save", "arguments": {"path": scene}},
                {"tool": "scene_load", "arguments": {"path": scene}},
                {"tool": "python_run", "arguments": {"code": setup + REOPEN}},
                {"tool": "python_run", "arguments": {"code": setup + PAIRED}},
                {"tool": "python_run", "arguments": {"code": setup + ASSIGN}},
            ]))
            result = subprocess.run([HOST, "--recipe", str(recipe)], capture_output=True,
                                    env=dict(os.environ, OPERANDI_DEV_DATA=folder), text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual(len(rows), 6)
            self.assertTrue(all(row["ok"] for row in rows), result.stdout)
