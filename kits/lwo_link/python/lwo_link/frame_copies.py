"""Make one ordinary, single-frame LWS/LWO3 pair per cache sample."""
import math
import re
import struct

from . import layers, lwo3
from .lwo3 import LinkError

# Batch stages the whole set in memory so that a collision or write
# failure cannot leave a partly published sequence.
MAX_BYTES = 256 * 1024 * 1024
MAX_FRAMES = 1000
FRAME_LINE = re.compile(rb"(?m)^((?:Preview)?(?:First|Last)Frame|CurrentFrame) -?\d+(?=\r?$)")


def check_size(count, scene, model):
    if count > MAX_FRAMES or count * (len(model) + len(scene)) > MAX_BYTES:
        raise LinkError("Frame copies exceed 1,000 frames or 256 MiB. Shorten the scene range")


def paths(base, frame):
    stem = f"{base.stem}-{frame:04d}"
    return base.with_name(stem + ".lws"), base.with_name(stem + ".lwo")


def at_frame(scene, frame):
    """The native writer's new scene only. Leave animation keys untouched."""
    value = str(frame).encode("ascii")
    return FRAME_LINE.sub(lambda m: m[1] + b" " + value, scene)


def _sample(cache, index, byte_count):
    frames, points = struct.unpack_from(">II", cache)
    if not 0 <= index < frames or points * 12 != byte_count:
        raise LinkError("Frame copy does not match the cache point or frame count")
    start = 8 + frames * 4 + index * byte_count
    data = cache[start:start + byte_count]
    if len(data) != byte_count or not all(math.isfinite(x) for (x,) in struct.iter_unpack(">f", data)):
        raise LinkError("Frame copy has missing or invalid point coordinates")
    return data


def _bounds(data):
    points = struct.iter_unpack(">fff", data)
    first = next(points, None)
    if first is None:
        raise LinkError("Cannot compute bounds for an empty model")
    lower, upper = list(first), list(first)
    for point in points:
        for i, value in enumerate(point):
            lower[i] = min(lower[i], value)
            upper[i] = max(upper[i], value)
    return struct.pack(">6f", *lower, *upper)


def model_at(chunks, caches, index):
    """Update point positions and layer bounds, preserving other bytes."""
    body = bytearray()
    layer = None
    seen = set()
    for chunk in chunks:
        if chunk.id == b"LAYR":
            layer = int.from_bytes(chunk.data[:2], "big") + 1
        if chunk.id == b"PNTS":
            if layer not in caches or layer in seen:
                raise LinkError("Missing or duplicate point cache layer")
            seen.add(layer)
            data = _sample(caches[layer], index, len(chunk.data))
            body.extend(layers.chunk(chunk.id, data))
        elif chunk.id == b"BBOX":
            if layer not in seen:
                raise LinkError("Expected layer points before bounds")
            body.extend(layers.chunk(chunk.id, _bounds(data)))
        else:
            body.extend(chunk.raw)
    if seen != caches.keys():
        raise LinkError("Frame copy has a cache without a matching model layer")
    return lwo3.form(b"LWO3", body)
