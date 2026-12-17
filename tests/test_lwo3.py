"""The kit's LWO3 channel fingerprints and merges, on small made-up files.

Run from the repository root: python3 -B -m unittest discover -s tests
"""
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "kits", "lwo_link", "python"))

from lwo_link import lwo3, shot  # noqa: E402


def chunk(id, body):
    out = id + struct.pack(">I", len(body)) + body
    return out + (b"\0" if len(body) % 2 else b"")


def string(text):
    data = text + b"\0"
    return data + (b"\0" if len(data) % 2 else b"")


def square(points=None, uvs=None, weight=None):
    """One layer, one quad, surface "Default", optional UV and weight maps."""
    points = points or [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    body = chunk(b"TAGS", string(b"Default"))
    body += chunk(b"LAYR", struct.pack(">HH3f", 0, 0, 0, 0, 0) + string(b"Layer"))
    body += chunk(b"PNTS", b"".join(struct.pack(">3f", *p) for p in points))
    body += chunk(b"BBOX", struct.pack(">6f", 0, 0, 0, 1, 1, 0))
    if uvs:
        body += chunk(b"VMAP", b"TXUV" + struct.pack(">H", 2) + string(b"UVMap")
                      + b"".join(struct.pack(">H2f", i, *uv) for i, uv in enumerate(uvs)))
    if weight is not None:
        body += chunk(b"VMAP", b"WGHT" + struct.pack(">H", 1) + string(b"Weight")
                      + b"".join(struct.pack(">Hf", i, weight) for i in range(4)))
    body += chunk(b"POLS", b"FACE" + struct.pack(">5H", 4, 0, 1, 2, 3))
    body += chunk(b"PTAG", b"SURF" + struct.pack(">HH", 0, 0))
    return lwo3.form(b"LWO3", body)


UV = [(0, 0), (1, 0), (1, 1), (0, 1)]


class Lwo3Tests(unittest.TestCase):
    def test_same_file_same_fingerprints(self):
        self.assertEqual(lwo3.inspect(square(uvs=UV)), lwo3.inspect(square(uvs=UV)))

    def test_moving_a_point_changes_only_geometry(self):
        a = lwo3.inspect(square(uvs=UV))
        moved = [(0, 0, 0), (2, 0, 0), (1, 1, 0), (0, 1, 0)]
        b = lwo3.inspect(square(points=moved, uvs=UV))
        changed = sorted(k for k in a if a[k] != b[k])
        self.assertEqual(changed, ["geometry"])

    def test_negative_zero_counts_as_zero(self):
        flipped = [(-0.0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
        self.assertEqual(lwo3.inspect(square()), lwo3.inspect(square(points=flipped)))

    def test_merge_takes_only_the_chosen_channel(self):
        base = square(uvs=UV, weight=0.0)
        moved = [(0, 0, 0), (2, 0, 0), (1, 1, 0), (0, 1, 0)]
        incoming = square(points=moved, uvs=[(0, 0), (0.5, 0), (1, 1), (0, 1)], weight=1.0)
        out = lwo3.merge(base, incoming, ["uv"])
        got, old, new = lwo3.inspect(out), lwo3.inspect(base), lwo3.inspect(incoming)
        self.assertEqual(got["uv"], new["uv"])
        self.assertEqual(got["geometry"], old["geometry"])
        self.assertEqual(got["weights"], old["weights"])

    def test_merge_with_nothing_changed_returns_the_base(self):
        base = square(uvs=UV)
        self.assertEqual(lwo3.merge(base, square(uvs=UV), ["geometry", "uv"]), base)

    def test_merge_refuses_changed_topology(self):
        other = lwo3.form(b"LWO3", lwo3.read(square()[12:])[0].raw)  # TAGS only
        with self.assertRaises(lwo3.LinkError):
            lwo3.merge(square(), other, ["geometry"])

    def test_merge_refuses_renamed_maps(self):
        renamed = square(uvs=UV).replace(b"UVMap", b"Other")
        with self.assertRaises(lwo3.LinkError) as e:
            lwo3.merge(square(uvs=[(0, 0), (1, 0), (1, 1), (0, 0.5)]), renamed, ["uv"])
        self.assertIn("map names", str(e.exception))

    def test_material_transfer_is_refused_for_now(self):
        with self.assertRaises(lwo3.LinkError):
            a = square()
            # A different clip table makes materials differ.
            b = lwo3.form(b"LWO3", square()[12:] + chunk(b"FORM", b"CLIP" + chunk(b"STIL", string(b"a.png"))))
            lwo3.merge(a, b, ["materials"])

    def test_not_an_lwo3_file(self):
        with self.assertRaises(lwo3.LinkError):
            lwo3.inspect(b"FORM\0\0\0\x04LWO2")


class ShotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = temp.name
        self.obj = os.path.join(self.dir, "Thing.lwo")
        with open(self.obj, "wb") as f:
            f.write(square())

    def scene(self, load):
        return (b"LWSC\n8\n\nLoadObjectLayer 1 10000000 " + load + b"\n"
                b"Plugin Foo\nLoadObjectLayer 1 10000001 Elsewhere.lwo\nEndPlugin\n")

    def test_targets_and_stage_replace_only_the_top_level_load(self):
        data = self.scene(b"Thing.lwo")
        self.assertEqual(shot.targets(data, self.obj, self.dir), ["10000000:1"])
        new = os.path.join(self.dir, "Thing-op-1.lwo")
        out = shot.stage(data, self.obj, new, self.dir)
        self.assertIn(b"10000000 " + Path(new).as_posix().encode(), out)
        self.assertIn(b"Elsewhere.lwo", out)

    def test_quoted_path(self):
        data = self.scene(b'"' + self.obj.encode() + b'"')
        new = os.path.join(self.dir, "Thing-op-2.lwo")
        out = shot.stage(data, self.obj, new, self.dir)
        self.assertIn(b'"' + Path(new).as_posix().encode() + b'"', out)

    def test_refuses_unrelated_scene(self):
        with self.assertRaises(lwo3.LinkError):
            shot.targets(self.scene(b"Other.lwo"), self.obj, self.dir)

    def test_refuses_a_stray_carriage_return(self):
        with self.assertRaises(lwo3.LinkError):
            shot.targets(self.scene(b"Thing.lwo").replace(b"\n\n", b"\r\n\r"), self.obj, self.dir)

    def test_refuses_wrong_header(self):
        with self.assertRaises(lwo3.LinkError):
            shot.targets(b"LWSC\n5\n", self.obj, self.dir)


if __name__ == "__main__":
    unittest.main()
