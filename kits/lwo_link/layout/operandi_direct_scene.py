"""Canonical single-object LWSC 8 source for a transformed first send.

Both endpoints use this writer; the companion reconstructs the same bytes
from the authenticated numerical placement and its own derived model path.
No scene text, command, other item or plug-in is supplied by the client.
"""
from __future__ import absolute_import

import math
import os
import re

try:
    _INTEGERS = (int, long)  # Python 2.7 in Layout
except NameError:
    _INTEGERS = (int,)
_NUMBERS = _INTEGERS + (float,)
_SAFE_PATH = re.compile(r"^(?:[A-Za-z]:)?/[A-Za-z0-9_./ -]+\Z")


def placement_values(placement):
    """Nine finite channels: X/Y/Z, Heading/Pitch/Bank, scale X/Y/Z."""
    if not isinstance(placement, (list, tuple)) or len(placement) != 9:
        raise ValueError("A Layout placement requires nine numeric channels")
    values = []
    for value in placement:
        if isinstance(value, bool) or not isinstance(value, _NUMBERS):
            raise ValueError("A Layout placement requires finite numeric channels")
        try:
            value = float(value)
        except (OverflowError, ValueError):
            raise ValueError("A Layout placement requires finite numeric channels")
        if math.isnan(value) or math.isinf(value):
            raise ValueError("A Layout placement requires finite numeric channels")
        values.append(value)
    if any(value <= 0.0 for value in values[6:]):
        raise ValueError("A Layout placement requires positive scale channels")
    return values


def _model_path(model_path):
    """Match the companion's local path syntax before serializing an LWS row."""
    if not isinstance(model_path, (str, type(u""))):
        raise ValueError("The staged model requires a simple local path")
    name = model_path.replace("\\", "/")
    if (not os.path.isabs(name) or name.startswith("//") or not _SAFE_PATH.match(name)
            or any(part in (".", "..") for part in name.split("/"))
            or not name.lower().endswith(".lwo")):
        raise ValueError("The staged model requires a simple local LWO path")
    return name


_HEADER = """LWSC
8

FirstFrame 0
LastFrame 60
FrameStep 1
PreviewFirstFrame 0
PreviewLastFrame 60
PreviewFrameStep 1
CurrentFrame 0
FramesPerSecond 24
ColorSpaceLightColor "Linear" "none"

"""
_CHANNEL = """Channel %d
{ Envelope
  1
  Key %s 0 0 0 0 0 0 0 0
  Behaviors 1 1
}
"""
_FOOTER = """RotationOrder 3
PivotPosition 0 0 0

AmbientColor 1 1 1
AmbientIntensity 0.05

"""


def scene_bytes(model_path, placement):
    """Serialize only one ordinary layer and nine static channel keys."""
    name, values = _model_path(model_path), placement_values(placement)
    body = "LoadObjectLayer 1 10000000 %s\nShowObject 6 7\nObjectMotion\nNumChannels 9\n" % name
    channels = "".join(_CHANNEL % (index, format(value, ".17g"))
                       for index, value in enumerate(values))
    return (_HEADER + body + channels + _FOOTER).encode("ascii")
