"""The materials channel of an LWO Link.

Receive keeps the receiving Material Group's place and layer ids: a
layout change would mean remapping layer channels, instances and locator
references. Only groups whose structure still matches the incoming one
are updated, and only the settings an LWO3 surface carries.
Send checks that Operandi's LWO3 export kept the original network.
"""
import copy
import json

from .lwo3 import LinkError, digest

ARCHIVE = "LWO3.SURF.v1."
CLIP = "LWO3.CLIP.v1."
PREVIEW = "LWO3.PREVIEW.v1"
# Principled slots the LWO3 reader always fills.
BASIC = ("diffuse_color", "metallic", "specular_amount", "refractive_index",
         "roughness", "transparent_amount", "luminous_color", "luminous_intensity")
# Slots an imported network fills; a link made in Operandi keeps its own.
IMPORTED = ("refraction_roughness", "anisotropy", "transparent_color",
            "absorption_distance", "subsurface_amount", "subsurface_distance",
            "sheen", "clearcoat_amount", "clearcoat_roughness", "bump_amplitude")
IMPORTED_OPENPBR = ("subsurface_albedo", "subsurface_uses_diffuse")
BASIC_MORE = ("use_refractive_index",)
IMPORTED_MORE = ("subsurface_phase",)


def _archive(kind):
    return kind.startswith(ARCHIVE) or kind.startswith(CLIP) or kind == PREVIEW


def _tags(node):
    return (node.get("extras") or {}).get("tags") or []


def _kind(node):
    (name, value), = node["kind"].items() if isinstance(node["kind"], dict) \
        else ((node["kind"], None),)
    return name, value


# -- noticing native edits ------------------------------------------------------

def fingerprint(host, tags):
    """A digest of the named materials as Operandi holds them, so an edit
    with no LWO3 form (it doesn't change the export) still counts."""
    out = []
    for tag in sorted(tags):
        try:
            m = host.material_get(tag)
        except Exception:
            continue
        out.append([tag, m["group"], m["layers"]])
    return digest(json.dumps(out, sort_keys=True).encode())


def used_tags(host, ids):
    tags = set()
    for id in ids:
        tags.update(t for t in host.mesh_get(id, data=True).get("materials", []) if t)
    return tags


# -- receiving ---------------------------------------------------------------------

def _check_group(material, name, require_source):
    group = material["group"]
    if group.get("parent") is not None or not group["layer"]["enable"] or (
            require_source and not any(t["kind"] == ARCHIVE + "0" for t in _tags(group))):
        raise LinkError("Surface '%s' needs a unique material group" % name)
    return group


def _image(material, node):
    _, texture = _kind(node)
    source = texture.get("source") or {}
    image = (source.get("ImageMap") or {}).get("image") if isinstance(source, dict) else None
    path = material["images"].get(str(image)) if image is not None else None
    if path is None:
        raise LinkError("Missing linked image")
    return path


def _layer(name, target, incoming, imported, old, new):
    """target updated from incoming, or a refusal."""
    conflict = LinkError("Incompatible shader layer '%s'. Receive as a separate object"
                         % target["name"])
    extras = target.get("extras") or {}
    if (extras.get("locked") or extras.get("library") or extras.get("instance")
            or extras.get("reference") is not None or not target["layer"]["enable"]
            or target["layer"]["invert"] != incoming["layer"]["invert"]
            or target["layer"]["blend"] != incoming["layer"]["blend"]):
        raise conflict
    out = copy.deepcopy(target)
    a_kind, a = _kind(out)
    b_kind, b = _kind(incoming)
    if a_kind != b_kind:
        raise conflict
    if a_kind == "Group":
        if a != b:
            raise conflict
        kept = [t for t in _tags(out) if not _archive(t["kind"])]
        kept += [t for t in _tags(incoming) if _archive(t["kind"])]
        out.setdefault("extras", {})["tags"] = kept
        if not kept:
            out["extras"].pop("tags")
    elif a_kind == "Material":
        if a["shading_model"] != b["shading_model"]:
            raise conflict
        for key in BASIC + (IMPORTED if imported else ()):
            a[key] = b[key]
        if imported:
            for key in IMPORTED_OPENPBR:
                a["openpbr"][key] = b["openpbr"][key]
        more = a.setdefault("more", {})
        for key in BASIC_MORE + (IMPORTED_MORE if imported else ()):
            # An absent "more" holds defaults; dropping the key restores one.
            if key in (b.get("more") or {}):
                more[key] = b["more"][key]
            else:
                more.pop(key, None)
        if not more:
            a.pop("more")
    elif a_kind == "Texture":
        if a["effect"] != b["effect"] or "ImageMap" not in (a.get("source") or {}) \
                or "ImageMap" not in (b.get("source") or {}):
            raise conflict
        if _image(old, target) != _image(new, incoming):
            raise conflict
        la = old["locators"].get(str(a.get("locator")))
        lb = new["locators"].get(str(b.get("locator")))
        if la is None or lb is None or la != lb:
            raise conflict
        a["source"]["ImageMap"]["settings"] = b["source"]["ImageMap"].get("settings")
    else:
        raise conflict
    if a_kind == "Texture":
        out["layer"]["opacity"] = incoming["layer"]["opacity"]
    return out


def _children(material, parent):
    return [n for n in material["layers"] if n.get("parent") == parent]


def plan_one(name, old, new):
    """The layers to write so the scene's surface `name` matches the
    incoming one, or a refusal. Nothing is written."""
    group = _check_group(old, name, False)
    incoming = _check_group(new, name, True)
    mismatch = LinkError("Surface '%s' has a different layer structure" % name)
    imported = any(_archive(t["kind"]) for t in _tags(group))
    changes = {"group": _layer(name, group, incoming, imported, old, new), "layers": []}
    ours = _children(old, group["id"])
    theirs = _children(new, incoming["id"])
    if len(ours) != len(theirs) or sum(1 for n in theirs if _kind(n)[0] == "Material") != 1:
        raise mismatch
    for target, source in zip(ours, theirs):
        if _children(old, target["id"]) or _children(new, source["id"]):
            raise mismatch
        changes["layers"].append(_layer(name, target, source, imported, old, new))
    return changes


def check_receive(host, link_ids, incoming_meshes, path):
    """The surfaces to update, after checking nothing outside the link
    shares them and each polygon keeps its surface."""
    tags = set()
    for id, src in zip(link_ids, incoming_meshes):
        ours = host.mesh_get(id, data=True).get("materials", [])
        theirs = src.get("materials", [])
        if list(ours) != list(theirs):
            raise LinkError("Surface assignment changed. Receive as a separate object")
        tags.update(t for t in theirs if t)
    for item in host.items():
        if item["id"] in link_ids or item.get("kind") != "mesh":
            continue
        shared = tags & set(host.mesh_get(item["id"], data=True).get("materials", []))
        if shared:
            raise LinkError("Surface '%s' is shared with another item" % sorted(shared)[0])
    found = host.file_materials(path)
    for note in found.get("notes", []):
        if "Used a default material" in note:
            raise LinkError("Cannot safely receive. %s" % note)
    return sorted(tags), found["materials"]


def plan(host, link_ids, incoming_meshes, path):
    """Every surface update a materials receive makes, checked first so a
    refusal leaves everything as it was."""
    tags, incoming = check_receive(host, link_ids, incoming_meshes, path)
    out = []
    for name in tags:
        if name not in incoming:
            raise LinkError("Missing imported surface '%s'" % name)
        out.append((name, plan_one(name, host.material_get(name), incoming[name])))
    return out


def apply(host, plans):
    for name, changes in plans:
        host.material_set(name, changes)


# -- sending -------------------------------------------------------------------------

def approximate(notes):
    """Whether Operandi's export replaced an archived network with an
    approximation (its own notes say so)."""
    return any(("unsupported" in n and "No archived LWO3 surface" not in n)
               or "omitted from conversion" in n for n in notes)
