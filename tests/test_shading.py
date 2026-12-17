import struct
import unittest
from host_recipe import HOST, run_recipe
from test_lwo3 import square, chunk, string, UV
from lwo_link import lwo3, shading

def extra(raw, contents):
    return lwo3.Object(lwo3.form(b"LWO3", raw[12:] + contents))

def parts(name, offset):
    tags = chunk(b"TAGS", string(b"unused") * offset + string(name))
    return extra(square(), tags + chunk(b"PTAG", b"PART"+struct.pack(">HH", 0, offset+1)))

class ShadingTests(unittest.TestCase):
    def test_complete_native_and_preserved_surface(self):
        self.assertEqual(shading.material_losses([
            "Paint: No archived LWO3 surface. Converted to static Principled values. Original network and unsupported inputs omitted",
            "Base: No archived LWO3 surface. Converted to a new Principled material with a UV image. Original network and unsupported inputs omitted",
            "Tint: preserved original LWO3 node network unchanged. Kept 1 native procedural or utility nodes for Layout. Operandi previews their stored material defaults. Surface settings outside the network rebuilt",
            "Tint: check normal orientation and bump strength in the receiving renderer",
            "Paint: baked Color UV rotation and repeat into additional map 'UV2'",
        ]), [])

    def test_loss_reasons(self):
        losses = [
            "Paint: texture or procedural input approximated with a constant, this texture omitted",
            "Tint: preserved original LWO3 node network unchanged. RGB-only layer approximated with Image Color. Transparent pixels can use the picture’s alpha. Surface settings outside the network rebuilt",
            "Each LWO3 material uses the first item with that tag. Item, part and selection set masks can shade other polygons differently",
            "Paint: one picture drives colour and data inputs. Check the shared clip colour space",
            "Conflicting colour spaces for 'Panel.png'. The object uses the project defaults for this picture",
            "Paint: unsupported Normal texture or adjustment omitted from conversion",
            "Paint: No matching LWO3 material group. Converted to static Principled values. Original network and unsupported inputs omitted",
            "No archived LWO3 surface: Unsupported or damaged LWO3 network. Converted to static Principled values. Original network and unsupported inputs omitted",
        ]
        self.assertEqual(shading.material_losses(losses), losses)

    def test_untouched_and_edited_map_names(self):
        left = lwo3.Object(square(uvs=UV, weight=1))
        right = lwo3.Object(square(uvs=UV, weight=.5))
        self.assertEqual(shading.differences(left, left), [])
        self.assertEqual(shading.differences(left, right), ["Layer 1 — weight 'Weight' values differ."])
        after = lwo3.Object(square(uvs=UV, weight=1).replace(b"UVMap", b"Atlas"))
        notes = shading.differences(left, after)
        self.assertEqual(len(notes), 2)
        self.assertIn("UV 'Atlas' exists only in Layout", notes[0])
        self.assertIn("UV 'UVMap' exists only in Operandi", notes[1])

    def test_morph_type_changes_and_seam_normals(self):
        def morph(kind):
            return chunk(b"VMAP", kind+b"\0\3"+string(b"Flex")+struct.pack(">H3f",0,.5,0,0))
        corner = chunk(b"VMAD", b"NORM\0\3"+string(b"Shade")+struct.pack(">HH3f",0,0,0,0,1))
        rgb = chunk(b"VMAP", b"RGB \0\3"+string(b"Tint")+struct.pack(">H3f",0,0,0,1))
        a = extra(square(), morph(b"SPOT"))
        b = extra(square(), morph(b"MORF")+corner+rgb)
        notes = "\n".join(shading.differences(a,b))
        for message in ["normal 'Shade'", "color 'Tint'", "relative morph 'Flex'", "absolute morph 'Flex'"]:
            self.assertIn(message, notes)
        before = lwo3.form(b"LWO3", square()[12:] + morph(b"SPOT"))
        edited = lwo3.form(b"LWO3", square()[12:] + morph(b"MORF") + corner + rgb)
        self.assertEqual(lwo3.merge(before, edited, ["geometry"]), before)

    def test_tag_index_is_not_a_part_name(self):
        self.assertFalse(shading.differences(parts(b"Hull",1),parts(b"Hull",0)))
        self.assertIn("part tags",shading.differences(parts(b"Roof",1),parts(b"Hull",1))[0])

    def test_malformed_untracked_metadata_only_warns(self):
        here = extra(square(),chunk(b"VMAD",b"NORM"))
        self.assertIn("Could not compare",shading.differences(here,lwo3.Object(square()))[0])


    @unittest.skipUnless(HOST, "Needs a Python-enabled Operandi editor")
    def test_editor_keeps_layout_shading_when_a_texture_cannot_transfer(self):
        run_recipe(self, PROCEDURAL)


PROCEDURAL = r"""
from lwo_link import lwo3, shading
obj = root / "original.obj"
obj.write_text("mtllib paint.mtl\no Triangle\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvn 1 0 0\nusemtl Paint\nf 1//1 2//1 3//1\n")
(root / "paint.mtl").write_text("newmtl Paint\nKd 0.8 0.2 0.1\n")
item = op.import_file(obj)[0]
op.select_items([item])
base = root / "Original.lwo"
link.run(op, "create", file=str(base))
old = lwo3.Object(base.read_bytes())
m = op.material_get("Paint")
g, layer = m["group"]["id"], m["layers"][0]["id"]
op.run("operandi.nodes.add", group=g, node="noise3d", type="float")
op.run("operandi.nodes.connect", group=g, to=f"layer:{layer}.specular_amount", **{"from":"NoiseFloat"})
pts = op.mesh_get(item)["points"]
pts[0] = (0., 0., .5)
op.mesh_set(pts,item=item,uvs={"Atlas":[[p[:2] for p in pts]]})
status = link.run(op, "status")
assert "approximated with a constant" in status, status
assert "UV 'Atlas' exists only in Operandi" in status, status
before = op.tag(item,link.TAG)
for channels in ["materials", "geometry,materials", "uv"]:
    try:
        link.run(op, "send", channels=channels)
        raise AssertionError(channels)
    except lwo3.LinkError as exc:
        if "materials" in channels:
            assert "approximated with a constant" in str(exc), str(exc)
    assert op.tag(item,link.TAG)==before
    assert not list(root.glob("*-op-*"))
link.run(op, "send", channels="geometry")
record=link.Link.from_json(op.tag(item,link.TAG))
published=lwo3.Object(Path(record.object).read_bytes())
assert published.hashes["geometry"]!=old.hashes["geometry"]
assert published.hashes["materials"]==old.hashes["materials"]
assert published.hashes["uv"]==old.hashes["uv"]
assert not shading.differences(old,published)
status=link.run(op,"status")
assert "materials (Operandi)" in status and "uv (Operandi)" in status
"""
