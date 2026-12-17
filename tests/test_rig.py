"""Editable Layout bones from the same generic data used by the real host."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kits" / "lwo_link" / "python"))

from lwo_link import rig, sampled  # noqa: E402
from lwo_link.lwo3 import LinkError  # noqa: E402


def item(joint, position=(0., 0., 0.), rotation=(0., 0., 0.)):
    return {"joint": joint, "rig": [], "channels": {},
            "pivot": {"position": [0.] * 3, "rotation": [0.] * 3},
            "transform": {"translation": list(position), "rotation": list(rotation),
                          "scale": [1.] * 3, "zxy": False}}


class Host:
    def __init__(self):
        self.skeleton = [
            dict(id=3, name="Upper", parent=None, firstChild=4, children=[4]),
            dict(id=4, name="Lower", parent=3, firstChild=None, children=[]),
        ]
        self.mesh = {"points": [[0., 0., 0.], [1., -.1, -.1], [2., -.1, -.1]],
                     "weights": {"Shoulder": {0: 1., 1: .5}, "Elbow": {1: .5, 2: 1.}}}
        self.skin = {"interpolation": "linear", "threshold": 0., "sharpness": 0.,
                     "limitSources": False, "maxSources": 3,
                     "joints": [dict(joint=i, kind="joint", enable=True, missing=False,
                                     influence="linear", map=name)
                                for i, name in ((3, "Shoulder"), (4, "Elbow"))]}
        self.anim = {2: item(False), 3: item(True, rotation=(0., math.pi/2, 0.)),
                     4: item(True, position=(0., 0., 1.), rotation=(-math.pi/2, 0., 0.))}
        self.anim[4]["channels"]["rot.X"] = {"rest": 0., "curve": {"keys": [
            {"time": 0, "value": 0.}, {"time": 127008000000, "value": -math.pi/2}]}}

    def items(self):
        return [{"id": 2, "parent": None}] + self.skeleton

    def mesh_get(self, item, data):
        assert item == 2 and data
        return self.mesh

    def anim_get(self, item):
        return self.anim[item]

    def query(self, key, **kwargs):
        if key == "operandi.skin.query" and kwargs == {"item": 2}:
            return self.skin
        assert key == "operandi.skel.query" and not kwargs
        return {"joints": self.skeleton}

    def file_axes(self):
        return [[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]]


def numbers(block, name):
    return [float(x) for x in block.split(name + " ", 1)[1].splitlines()[0].split()]


def motion(block):
    return [float(line.split()[1]) for line in block.splitlines() if line.strip().startswith("Key ")]


class RigTests(unittest.TestCase):
    def test_tiny_positive_weights_must_not_disappear_from_the_binding(self):
        host = Host()
        host.mesh["weights"]["Elbow"][2] = 1e-60
        with self.assertRaisesRegex(LinkError, "round to zero"):
            rig.blocks(host, 2, 0x10000000)

    def test_bind_uses_setup_and_map_names_even_in_a_bent_pose(self):
        host = Host()
        text = rig.blocks(host, 2, 0x10000002, first=-.5)
        host.anim[4]["transform"]["rotation"] = [0.] * 3
        self.assertEqual(text, rig.blocks(host, 2, 0x10000002, first=-.5))
        upper, lower = text.split("AddBone 40010002")
        self.assertIn("AddBone 40000002", upper)
        self.assertIn("ParentItem 10000002", upper)
        self.assertIn("ParentItem 40000002", lower)
        self.assertIn("BoneWeightMapName Shoulder", upper)
        self.assertIn("BoneWeightMapName Elbow", lower)
        self.assertEqual(text.count("BoneNormalization 1"), 2)
        self.assertEqual(text.count("BoneWeightMapOnly 1"), 2)
        self.assertEqual(text.count(" -0.5 0 0 0 0 0 0 0"), 18)
        self.assertTrue(text.endswith("EndBones\nPlugin MeshDeformerHandler 2 _Bones\nEndPlugin\n"))
        for block in (upper, lower):
            pose = motion(block)
            self.assertEqual(len(pose), 9)
            self.assertEqual(numbers(block, "BoneRestPosition"), pose[:3])
            for a, b in zip(numbers(block, "BoneRestDirection"), pose[3:6]):
                self.assertAlmostEqual(math.radians(a), b)
            self.assertEqual(numbers(block, "BoneRestLength"), [1.])
        self.assertAlmostEqual(motion(upper)[3], math.pi/2)
        self.assertEqual(motion(lower), [0., 0., 1., 0., 0., 0., 1., 1., 1.])

    def test_keying_lower_pitch_bends_the_forearm_and_blends_the_elbow(self):
        host = Host()
        upper, lower = rig.blocks(host, 2, 0x10000000).split("AddBone 40010000")
        parent = sampled._local(motion(upper))
        pose = motion(lower)
        rest = sampled._mul4(parent, sampled._local(pose))
        pose[4] = -math.pi/2
        key = sampled._mul4(parent, sampled._local(pose))
        delta = sampled._mul4(key, rig._inverse(rest))
        for index, expected in enumerate(((0., 0., 0.), (1.05, -.05, .1), (1.1, 1., .1))):
            x, y, z = host.mesh["points"][index]
            source = (x, y, -z, 1.)
            weight = host.mesh["weights"]["Elbow"].get(index, 0.)
            for axis, value in enumerate(expected):
                moved = sum(a*b for a, b in zip(delta[axis], source))
                self.assertAlmostEqual((1.-weight)*source[axis] + weight*moved, value)

    def test_mesh_space_and_pitch_poles(self):
        host = Host()
        host.anim[2]["transform"]["translation"] = [1., 2., 3.]
        host.anim[3]["transform"]["translation"] = [4., 5., 6.]
        for sign in (-1, 1):
            host.anim[3]["transform"]["rotation"] = [sign * math.pi/2, 0., 0.]
            upper, lower = rig.blocks(host, 2, 0x10000000).split("AddBone 40010000")
            self.assertEqual(motion(upper)[:3], [3., 3., -3.])
            world = sampled._mul4(sampled._local(motion(upper)), sampled._local(motion(lower)))
            self.assertAlmostEqual(world[0][3], 3.)
            self.assertAlmostEqual(world[1][3], 3. - sign)
            self.assertAlmostEqual(world[2][3], -3.)

    def test_rejects_incomplete_or_unsupported_rigs(self):
        for mutation in (lambda h: h.skin.update(interpolation="dualQuaternion"),
                         lambda h: h.skin.update(limitSources=True, maxSources=1),
                         lambda h: h.skin.update(threshold=.01),
                         lambda h: h.skin["joints"][0].update(influence="smooth"),
                         lambda h: h.skin["joints"][1].update(missing=True),
                         lambda h: h.skin["joints"][1].update(kind="item"),
                         lambda h: h.skin["joints"][1].update(enable=False),
                         lambda h: h.skin["joints"][1].update(map="Shoulder"),
                         lambda h: h.mesh["weights"].pop("Elbow"),
                         lambda h: h.mesh["weights"]["Elbow"].pop(2),
                         lambda h: h.mesh["weights"]["Elbow"].update({2: math.nan}),
                         lambda h: h.skeleton[0].update(name="Bad\nAddBone 40000001"),
                         lambda h: h.skeleton[1].update(parent=None),
                         lambda h: h.anim[3].update(rig=[{"kind": "ik"}]),
                         lambda h: h.anim[3]["transform"].update(scale=[1., 2., 1.]),
                         lambda h: h.anim[4]["transform"].update(translation=[0.] * 3)):
            host = Host()
            mutation(host)
            with self.subTest(line=mutation.__code__.co_firstlineno), self.assertRaises(LinkError):
                rig.blocks(host, 2, 0x10000000)
