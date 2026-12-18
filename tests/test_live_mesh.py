"""Synthetic LWO3 snapshots for the Python 2.7/3 Layout mesh verifier."""
from contextlib import contextmanager
import os
import struct
import sys
import unittest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "kits", "lwo_link", "layout"))
from operandi_live_mesh import merge, verify, verify_mesh


_POINTS = ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0))
_NAMES = (b"Paint", b"Trim")
_DEFAULT_ATTRS = b"\0\0\0\0\0\0\0\x06"


def _chunk(kind, body):
    return struct.pack(">4sI", kind, len(body)) + body + b"\0" * (len(body) % 2)


def _string(value):
    return value + b"\0" * (2 - len(value) % 2)


def _surface(name, color, smoothing):
    header = _chunk(b"    ", _string(name) + _string(b""))
    nodes = _chunk(b"FORM", b"NODS" + _chunk(b"COLR", color))
    return _chunk(b"FORM", b"SURF" + header + _chunk(b"SMAN", struct.pack(">f", smoothing)) + nodes)


def _clip(image):
    return _chunk(b"FORM", b"CLIP" + _chunk(b"STIL", _string(image)))


def _prop(points=_POINTS, faces=((0, 1, 2, 3),), assignments=(b"Paint",),
          names=_NAMES, uv_name=b"Atlas", corner=None, native=False, extra=b"",
          color=b"Red", smooth=0.0, image=b"Old.png", map_kind=b"TXUV",
          layer=0, layer_suffix=b"", map_attrs=_DEFAULT_ATTRS,
          corner_attrs=None, point_map=True, pivot=(0., 0., 0.), polygon_type=b"FACE"):
    uv_header = map_kind + struct.pack(">H", 2) + _string(uv_name)
    attrs = _chunk(b"VMPA", map_attrs) if native else b""
    parts = [
        _chunk(b"TAGS", b"".join(_string(name) for name in names)),
        _chunk(b"LAYR", struct.pack(">HH3f", layer, 0, *pivot) + _string(b"Prop") + layer_suffix),
        _chunk(b"PNTS", b"".join(struct.pack(">3f", *point) for point in points)),
        _chunk(b"POLS", polygon_type + b"".join(
            struct.pack(">%dH" % (len(face) + 1), len(face), *face) for face in faces)),
        _chunk(b"PTAG", b"SURF" + b"".join(
            struct.pack(">HH", face, names.index(name)) for face, name in enumerate(assignments))),
    ]
    if point_map:
        parts.insert(3, attrs + _chunk(b"VMAP", uv_header + struct.pack(">H2f", 0, 0, 0)))
    if corner is not None:
        if native and corner_attrs is not None:
            attrs = _chunk(b"VMPA", corner_attrs) if corner_attrs else b""
        parts.insert(-1, attrs + _chunk(b"VMAD", uv_header + struct.pack(">HH2f", *corner)))
    if native:
        parts.insert(0, _chunk(b"OTAG", b"TXUV" + _string(uv_name)))
    surfaces = b"".join(_surface(name, color, smooth) for name in names)
    return _chunk(b"FORM", b"LWO3" + b"".join(parts) + extra + surfaces + _clip(image))


class LiveMeshTests(unittest.TestCase):
    @contextmanager
    def _refuses(self, reason):
        with self.assertRaises(ValueError) as result:
            yield
        self.assertIn(reason, str(result.exception))

    def test_subdivision_type_changes_and_readback(self):
        face = _prop()
        for kind in (b"PTCH", b"SUBD"):
            with self.subTest(kind=kind):
                subdivided = _prop(polygon_type=kind)
                result = merge(face, face, subdivided)
                verify_mesh(subdivided, result)
                with self._refuses("polygon type"):
                    verify_mesh(face, result)
                verify_mesh(face, merge(subdivided, result, face))
                with self._refuses("polygon type"):
                    merge(face, subdivided, face)

    def test_layout_regenerates_only_its_default_adaptive_level_map(self):
        def adaptive(value=3.0, point=0, name=b"APS.Level"):
            return (_chunk(b"VMPA", _DEFAULT_ATTRS) +
                    _chunk(b"VMAD", b"APSL" + struct.pack(">H", 1) + _string(name) +
                           struct.pack(">HHf", point, 0, value)))
        for kind in (b"PTCH", b"SUBD"):
            original = _prop(polygon_type=kind)
            generated = _prop(polygon_type=kind, extra=adaptive())
            verify_mesh(original, generated)
            verify_mesh(_prop(), merge(original, generated, _prop()))
            for invalid in (adaptive(value=4.0), adaptive(point=1), adaptive(name=b"Artist")):
                with self.assertRaises(ValueError):
                    verify_mesh(original, _prop(polygon_type=kind, extra=invalid))
        with self.assertRaises(ValueError):
            verify_mesh(_prop(), _prop(extra=adaptive()))

    def test_topology_and_seam_replace_mesh_with_live_shading_intact(self):
        source = _prop()
        metadata = _chunk(b"DESC", _string(b"Keep this note"))
        current = _prop(native=True, color=b"New", smooth=1.0, image=b"New.png",
                        names=(b"Trim", b"Paint"), extra=metadata)
        staged = _prop(points=_POINTS + ((0.5, 0.5, 0),), faces=((0, 1, 4), (1, 2, 3, 4)),
                       assignments=(b"Trim", b"Paint"), corner=(4, 1, 0.5, 0.25))
        merged = merge(source, current, staged)
        verify_mesh(staged, merged)
        self.assertIn(metadata, merged)
        self.assertIn(_clip(b"New.png"), merged)
        self.assertIn(_surface(b"Paint", b"New", 1.0), merged)
        self.assertIn(_chunk(b"OTAG", b"TXUV" + _string(b"Atlas")), merged)
        self.assertEqual(merged.count(_chunk(b"VMPA", _DEFAULT_ATTRS)), 2)
        verify(merged, merged)

    def test_live_divergence_refuses_geometry_uv_assignment_and_layer_changes(self):
        source = _prop()
        changes = (
            (dict(points=_POINTS[:-1] + ((0, 2, 0),)), "point positions"),
            (dict(faces=((0, 3, 2, 1),)), "polygon topology"),
            (dict(corner=(0, 0, 1, 0)), "UV maps"),
            (dict(assignments=(b"Trim",)), "surface assignments"),
            (dict(layer=1), "layer name, index or pivot"),
        )
        for arguments, reason in changes:
            with self._refuses(reason):
                merge(source, _prop(native=True, **arguments), source)

    def test_new_material_or_uv_map_names_refuse(self):
        source = _prop()
        current = _prop(native=True)
        with self._refuses("surface name"):
            merge(source, current, _prop(names=(b"Blue",), assignments=(b"Blue",)))
        with self._refuses("renamed a UV map"):
            merge(source, current, _prop(uv_name=b"Second"))

    def test_rejects_unsupported_dependencies_and_invalid_mesh(self):
        source = _prop()
        changes = (
            dict(extra=_chunk(b"LAYR", b"")),
            dict(extra=_chunk(b"PTAG", b"PART\0\0\0\0")),
            dict(extra=_chunk(b"VMPA", _DEFAULT_ATTRS)),
            dict(extra=_chunk(b"FORM", b"ENVL")),
            dict(layer_suffix=b"\0\0"),
            dict(map_kind=b"MORF"),
            dict(points=((float("nan"), 0, 0),) + _POINTS[1:]),
            dict(faces=((0, 1, 4),)),
            dict(faces=((0, 1, 1),)),
            dict(corner=(4, 0, 1, 0)),
            dict(corner=(0, 1, 1, 0)),
            dict(assignments=()),
        )
        for arguments in changes:
            with self.assertRaises(ValueError):
                merge(source, source, _prop(**arguments))
        with self.assertRaises(ValueError):
            merge(source, source, source[:-1])

    def test_readback_refuses_shader_clip_and_map_attribute_changes(self):
        source = _prop()
        current = _prop(native=True)
        expected = merge(source, current, source)
        for changed, reason in (
            (_prop(native=True, color=b"New"), "surface data"),
            (_prop(native=True, smooth=0.5), "surface data"),
            (_prop(native=True, image=b"New.png"), "image clips"),
            (_prop(native=True, map_attrs=b"\0" * 8), "map attributes"),
        ):
            # Give the synthetic readback the same, independently made bounds.
            with_bounds = _chunk(b"BBOX", struct.pack(">6f", 0, 0, 0, 1, 1, 0))
            changed = _chunk(b"FORM", changed[8:] + with_bounds)
            verify_mesh(expected, changed)
            with self._refuses(reason):
                verify(expected, changed)

    def test_readback_refuses_seam_loss(self):
        source = _prop()
        current = _prop(native=True)
        expected = merge(source, current, _prop(corner=(0, 0, 1, 0)))
        wrong = merge(source, current, source)
        with self._refuses("UV maps"):
            verify(expected, wrong)

    def test_corner_only_map_cannot_drop_distinct_native_point_attributes(self):
        corner = (0, 0, 1, 0)
        attributes = b"\0\0\0\0\0\0\0\x05"
        source = _prop(corner=corner)
        current = _prop(corner=corner, native=True, map_attrs=attributes,
                        corner_attrs=_DEFAULT_ATTRS)
        staged = _prop(corner=corner, point_map=False)
        with self._refuses("drop native UV map attributes"):
            merge(source, current, staged)

        shared = _prop(corner=corner, native=True, map_attrs=attributes)
        result = merge(source, shared, staged)
        verify_mesh(staged, result)
        self.assertEqual(result.count(_chunk(b"VMPA", attributes)), 1)

    def test_new_corner_only_map_inherits_native_point_map_attributes(self):
        attributes = b"\0\0\0\0\0\0\0\x05"
        source = _prop()
        current = _prop(native=True, map_attrs=attributes)
        staged = _prop(corner=(0, 0, 1, 0), point_map=False)
        result = merge(source, current, staged)
        verify_mesh(staged, result)
        self.assertEqual(result.count(_chunk(b"VMPA", attributes)), 1)

    def test_existing_corner_map_keeps_its_own_default_attributes(self):
        corner = (0, 0, 1, 0)
        attributes = b"\0\0\0\0\0\0\0\x05"
        source = _prop(corner=corner)
        current = _prop(corner=corner, native=True, map_attrs=attributes, corner_attrs=b"")
        result = merge(source, current, source)
        self.assertEqual(result.count(_chunk(b"VMPA", attributes)), 1)

    def test_tag_table_order_and_signed_zero_do_not_change_mesh(self):
        restated = _prop(names=(b"Trim", b"Paint"), points=((-0.0, 0, 0),) + _POINTS[1:])
        verify_mesh(_prop(), restated)
