"""Send one new, committed prop to an authenticated Layout window."""
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import time
from dataclasses import dataclass

from . import direct_placement, files, layers, layout_setup, lwo3, materials, object_link, open_guard, open_model, revisions, shading
from .lwo3 import LinkError

# Both endpoints use the exact installed transport and receipt definitions.
_layout = Path(__file__).resolve().parents[2] / "layout"
sys.path.insert(0, str(_layout))
try:
    import operandi_direct_wire as direct_wire
    from operandi_direct_apply import _validate_placement as validate_layout_placement
finally:
    del sys.path[0]

ACTIONS = ("directPair", "directSend", "directConfirm", "directCancel", "directAbandon")
LIVE = "lwo_link.live"
WAIT = 4.0
POLL = 0.05
CHOOSE = "Choose a Layout window"
PENDING = "Send unconfirmed. Keep the original prop selected and click Check Pending Send."
_windows = []
_adopt_record = None
_confirm_scope = None
_abandon_scope = None


@dataclass(frozen=True)
class NewProp:
    item: int
    name: str
    data: bytes
    native_materials: str
    document: str
    mark: int
    placement: tuple | None = None

    def client(self):
        data = dict(item=self.item, name=self.name, model=lwo3.digest(self.data),
                    materials=self.native_materials, document=self.document, mark=self.mark, pid=os.getpid())
        if self.placement is not None:
            data["placement"] = list(self.placement)
        return data


def cancel():
    global _adopt_record, _confirm_scope, _abandon_scope
    _windows.clear()
    _adopt_record = None
    _confirm_scope = None
    _abandon_scope = None


def selected_is_new(host):
    """Do not reinterpret a malformed or partly selected existing link as a new prop."""
    return not any(object_link.TAG in (item.get("tags") or {})
                   for item in host.items() if item.get("selected"))


def _ready(host):
    mark = host.history()["mark"]
    open_guard.require_idle(host)
    if host.history()["mark"] != mark:
        raise LinkError("Finish the active tool before sending to Layout")
    return mark


def _translated_export(host, item, data):
    # Read the actual native world export's file-space layer pivot. No
    # assumption about axis conversion or handedness enters the link.
    with tempfile.TemporaryDirectory(prefix=".layout-placement-") as folder:
        path = Path(folder) / "World model.lwo"
        notes = host.export_file(path, format="lwo3", items=[item], local=False) or []
        world = path.read_bytes()
    pivots = layers.pivots(world)
    if len(pivots) != 1 or not any(struct.unpack(">3f", pivots[0])):
        raise LinkError("The native world export did not preserve the prop's translation")
    try:
        placed = layers.place(data, pivots)
    except (OverflowError, struct.error) as error:
        raise LinkError("The prop translation exceeds Layout's coordinate precision") from error
    layers.verify_translation(data, placed, world)
    return placed, notes


def _document_fingerprint(items, target):
    # Host IDs are document-local, so additionally pin the surrounding
    # item identities. Only the digest travels; no other item data or names.
    entries = []
    for entry in items:
        metadata = dict(entry)
        metadata.pop("selected", None)
        tags = dict(metadata.get("tags") or {})
        if entry["id"] == target:
            tags.pop(object_link.TAG, None)
        metadata["tags"] = tags
        entries.append(metadata)
    return lwo3.digest(json.dumps(entries, sort_keys=True).encode())


def _has_image_form(obj):
    # Archived surfaces can carry inline image clips even without a
    # top-level clip table. Keep file dependencies out of this preview.
    pending = list(obj.chunks)
    while pending:
        chunk = pending.pop()
        if chunk.id != b"FORM":
            continue
        kind = chunk.data[:4]
        if kind in (b"CLIP", b"STIL", b"ISEQ", b"ANIM", b"XREF"):
            return True
        pending.extend(lwo3.read(chunk.data[4:]))
    return False


def _prepare(host, committed=None):
    items = host.items()
    picked = [item for item in items if item.get("selected")]
    if len(picked) != 1 or picked[0].get("kind") != "mesh":
        raise LinkError("Select exactly one new polygon mesh to send to Layout")
    entry = picked[0]
    links = [item for item in items if object_link.TAG in (item.get("tags") or {})]
    if links and not (committed and len(links) == 1 and links[0]["id"] == entry["id"]
                      and object_link.Link.from_json(links[0]["tags"][object_link.TAG]).token == committed):
        raise LinkError("This direct-send preview supports one linked prop per Operandi document. "
                        "Select the existing linked prop to update it, or use New Layout Scene")
    mark = _ready(host)
    item = entry["id"]
    open_model._editable(host, item)
    placement = direct_placement.static_placement(host, entry)
    if not host.mesh_get(item)["polygons"]:
        raise LinkError("The selected mesh has no polygon faces to send")
    channels = None
    if placement.scene_import:
        data, notes, channels = direct_placement.scene_export(host, entry, placement)
    else:
        provisional = object_link.Link(ids=[item], pivots=[bytes(12).hex()])
        data, notes = object_link.export(host, provisional)
        if any(placement.translation):
            data, world_notes = _translated_export(host, item, data)
            notes = [*notes, *world_notes]
    incoming = lwo3.Object(data)
    open_model._plain(incoming)
    if _has_image_form(incoming):
        raise LinkError("This direct-send preview does not transfer image files. Use New Layout Scene for image materials")
    # With no matching native material group the exporter writes its
    # ordinary fallback surface. There is no original network to lose.
    fallback = (": No matching LWO3 material group. Converted to static Principled values. "
                "Original network and unsupported inputs omitted")
    losses = shading.material_losses([note for note in notes if not note.endswith(fallback)])
    if losses:
        raise LinkError("The selected prop uses unsupported materials. " + " ".join(losses))
    native = materials.fingerprint(host, materials.used_tags(host, [item]))
    if host.items() != items or direct_placement.static_placement(host, entry) != placement or _ready(host) != mark:
        raise LinkError("The Operandi document changed while checking the prop. Send again")
    return NewProp(item, str(entry["name"]), data, native, _document_fingerprint(items, item), mark, channels)


def _identity(record):
    return tuple(record[key] for key in direct_wire.IDENTITY)


def _label(card):
    return card["session"][:8].upper() + "  " + card["scene"]


def _display(host, cards):
    cards = sorted(cards, key=lambda card: (card["scene"], card["session"]))
    labels = [_label(card) for card in cards]
    if len(cards) > 1:
        labels.insert(0, CHOOSE)
        cards.insert(0, None)
    host.panel_choices(LIVE, "window", labels or ["Waiting for Layout"])
    host.panel_set(LIVE, "window", 0)
    _windows[:] = cards


def _choice(window):
    if window in ("", None):
        return None
    index = int(window)
    if not _windows and index == 0:
        return None
    if not 0 <= index < len(_windows):
        raise LinkError("Check the Layout window again")
    return _windows[index]


def _offers():
    offers = direct_wire.offers()
    fresh = {_identity(card) for card in offers}
    known = {card["pid"] for card in offers}
    if layout_setup.layout_processes() - known:
        raise LinkError("A running Layout window has no verified companion. Complete Copy Layout Setup in that window.")
    if any(_identity(card) not in fresh for card in direct_wire.running_offers()):
        raise LinkError("A Layout window is running but cannot be verified. Wait for it to respond; no send or launch")
    return offers


def _destination(host, window, launch, *, recheck=False):
    chosen = _choice(window)
    options = _offers()
    if chosen:
        previous = {_identity(card) for card in _windows if card}
        if previous != {_identity(card) for card in options}:
            _display(host, options)
            raise LinkError("The Layout windows changed. Choose again")
        matching = [card for card in options if _identity(card) == _identity(chosen)]
        if len(matching) == 1:
            return matching[0]
        _display(host, options)
        raise LinkError("The selected Layout scene changed. Choose again")
    if len(options) > 1:
        _display(host, options)
        action = "Check Connection" if recheck else "Send to Layout"
        raise LinkError("Several Layout windows are available. Choose the intended scene and click " + action)
    if len(options) == 1:
        if window not in ("", None) and len(_windows) > 1:
            _display(host, options)
            raise LinkError("The Layout windows changed. Check the destination again")
        return options[0]
    if window not in ("", None) and _windows:
        raise LinkError("The Layout destination disappeared. Check Connection again")
    if not launch:
        raise LinkError("No verified Layout window. Complete Copy Layout Setup first")
    launched = launch()
    options = _offers()
    if len(options) != 1 or not launched or _identity(options[0]) != _identity(launched):
        _display(host, options)
        raise LinkError("Layout did not report one clear destination. Check Connection")
    return options[0]



def is_direct(record):
    """Recognize the private first-send workspace, not a user-supplied shot."""
    return object_link.private_direct(record)


def _revision(record):
    stem = Path(record.object).stem
    match = re.fullmatch(r"model-op-([0-9a-f]{32})", stem)
    if stem == "model":
        revision = ""
    elif match:
        revision = match[1]
    else:
        raise LinkError("The direct Layout model is not an authorized revision")
    model, scene = direct_wire.revision_paths(record.token, revision)
    if (record.object, record.shot) != (model, scene):
        raise LinkError("The private Layout files are not an authorized revision pair")
    return revision


def recheck_revision(host, record, window, expected_native):
    """Explicitly rearm the exact verified private revision without editing the native link.

    The open-layout caller holds the same exclusive client lock. The signed
    request can register the matching live item, never add or replace it.
    Recovery may verify a newer revision while the original native tag is
    still current. Both identities remain pinned to the one linked prop.
    """
    global _adopt_record
    if (record.token, record.ids, record.targets) != (expected_native.token, expected_native.ids, expected_native.targets):
        raise LinkError("The verified revision does not belong to the selected Layout link")
    expected = expected_native.to_json()
    if object_link.selected_link(host).to_json() != expected:
        raise LinkError("The Operandi link changed before reconnecting")
    if not is_direct(record) or len(record.ids) != 1 or len(record.targets) != 1:
        raise LinkError("Select one original direct Layout link")
    target, _, layer = record.targets[0].partition(":")
    if layer != "1" or not re.fullmatch(r"1[0-9a-f]{7}", target):
        raise LinkError("The linked Layout item or layer changed")
    if not direct_wire.enabled():
        raise LinkError("Complete Copy Layout Setup before reconnecting this prop")
    revision = _revision(record)
    batch = files.Batch()
    model, scene = batch.read(record.object), batch.read(record.shot)
    if lwo3.inspect(model) != record.remote:
        raise LinkError("The saved Layout model changed. Review the linked revision before reconnecting")
    object_link.attach(object_link.Link.from_json(record.to_json()), record.shot, batch, scene)
    scope = (record.to_json(), expected)
    if _adopt_record != scope:
        _windows.clear()
        _adopt_record = scope
    card = _destination(host, window if _windows else "", launch=None, recheck=True)
    model_sha, shot_sha = lwo3.digest(model), lwo3.digest(scene)
    prior = direct_wire.pending_adopt(card)
    if prior:
        # A crashed client can leave this read-only check behind. A new
        # explicit check supersedes it; the original send journal is untouched.
        direct_wire.finish(prior)
    request = direct_wire.new_adopt(card, record.token, revision, target, model_sha, shot_sha)
    try:
        result = _wait(request)
        if not result or result.get("status") != "adopted":
            reason = (result or {}).get("reason", "The selected Layout window did not verify the linked live prop")
            raise LinkError(str(reason) + ". Check the intended scene before reconnecting")
        if (result.get("target") != target or result.get("model_sha") != model_sha
                or result.get("shot_sha") != shot_sha):
            raise LinkError("Layout did not verify the exact linked revision")
        if len([offer for offer in _offers() if _identity(offer) == _identity(card)]) != 1:
            raise LinkError("The Layout scene changed while reconnecting")
        if object_link.selected_link(host).to_json() != expected:
            raise LinkError("The Operandi link changed while reconnecting")
        batch.publish()
        return card["session"]
    finally:
        direct_wire.finish(request)


def adopt_revision(host, record, window=""):
    """Recheck a saved native link after Layout restarts or saves a new shot."""
    session = recheck_revision(host, record, window, record)
    from . import open_layout
    try:
        return open_layout.adopt_direct(host, record, session)
    except getattr(host, "CommandError", LinkError) as error:
        return "Verified the linked Layout prop. Could not display the connection: " + str(error)

def has_pending(record=None):
    """An unfinished first-send journal still owns its original link."""
    if record is not None and not is_direct(record):
        return False
    return any(record is None or req["ticket"] == record.token
               for req in direct_wire.pending_requests())


def _pending():
    pending = direct_wire.pending_requests()
    if len(pending) > 1:
        raise LinkError("Several Layout requests await reconciliation. Keep the recovery copies and check each scene")
    return pending[0] if pending else None


def _uncertain(request):
    return LinkError(PENDING + "\nRecovery folder  " + direct_wire.ticket_dir(request["ticket"]))


def _recovery_notice(request, result):
    return ("Send unconfirmed. Layout may have changed. " + str(result.get("reason", ""))
            + "\nRecovery folder  " + direct_wire.ticket_dir(request["ticket"])
            + "\nIf you discarded the failed Layout scene without saving, restart Layout in a fresh untitled empty scene and click Check Destinations.")


def _abandonable(cards, request):
    allowed, reasons = [], []
    for card in cards:
        try:
            direct_wire.abandon_allowed(card, request)
        except (OSError, ValueError) as error:
            reasons.append(str(error))
        else:
            allowed.append(card)
    return allowed, reasons


def _abandon_preview(host, request, cards=None):
    global _abandon_scope, _confirm_scope
    candidates, reasons = _abandonable(_offers() if cards is None else cards, request)
    _confirm_scope = None
    _abandon_scope = (request["ticket"], request["mac"]) if candidates else None
    _display(host, candidates)
    if not candidates:
        detail = "\n" + reasons[0] if reasons else ""
        return _recovery_notice(request, direct_wire.receipt(request)) + detail
    destination = _label(candidates[0]) if len(candidates) == 1 else "the intended new untitled Layout window"
    return ("Review " + destination + ". If you discarded the failed Layout scene without saving, "
            "click I Discarded the Failed Layout Scene. The recovery files will be kept.")


def _reviewable(cards, request):
    allowed, reasons = [], []
    for card in cards:
        try:
            direct_wire.review_allowed(card, request)
        except (OSError, ValueError) as error:
            reasons.append(str(error))
        else:
            allowed.append(card)
    return allowed, reasons

def _pending_preview(host, request):
    global _confirm_scope, _abandon_scope
    result = direct_wire.receipt(request)
    _abandon_scope = None
    if result and result.get("status") == "refused":
        return "Layout refused the first send. Click Check Pending Send or Cancel Pending Send to clear it."
    if result and result.get("status") == "recovery" and direct_wire.abandoned(request):
        return "The failed send was verified as abandoned. Click I Discarded the Failed Layout Scene to release its pending request."
    cards = _offers()
    original = [card for card in cards if _identity(card) == _identity(request)]
    if len(original) == 1:
        _confirm_scope = None
        _display(host, original)
        return "Check Pending Send in the original Layout window " + _label(original[0])
    eligible, reasons = _reviewable(cards, request)
    if not eligible and result and result.get("status") == "recovery":
        return _abandon_preview(host, request, cards)
    cards = eligible
    _display(host, cards)
    _confirm_scope = (request["ticket"], request["mac"]) if cards else None
    if not cards:
        detail = " " + reasons[0] if reasons else " Reopen the verified copy and use Check Destinations."
        return str(_uncertain(request)) + detail
    if len(cards) == 1:
        return "The original Layout window changed. Review " + _label(cards[0]) + " and click Check Pending Send."
    return "The original Layout window changed. Choose the intended scene and click Check Pending Send."


def _pending_destination(host, request, window):
    global _confirm_scope
    cards = _offers()
    scope = (request["ticket"], request["mac"])
    exact = [card for card in cards if _identity(card) == _identity(request)]
    if len(exact) == 1:
        if _confirm_scope == scope:
            _confirm_scope = None
            _display(host, exact)
            raise LinkError("The original Layout window is available again. Click Check Pending Send to verify it.")
        return exact[0], False
    if _confirm_scope != scope:
        raise LinkError(str(_uncertain(request)) + "\nThe original window changed. Click Check Destinations first.")
    cards, reasons = _reviewable(cards, request)
    old = {_identity(card) for card in _windows if card}
    current = {_identity(card) for card in cards}
    if old != current:
        _display(host, cards)
        _confirm_scope = scope if cards else None
        detail = " " + reasons[0] if reasons and not cards else ""
        raise LinkError("The Layout windows changed. Review the refreshed destination and click Check Pending Send again." + detail)
    chosen = _choice(window)
    if chosen is None:
        raise LinkError("Choose the intended Layout scene, then click Check Pending Send.")
    matches = [card for card in cards if _identity(card) == _identity(chosen)]
    if len(matches) != 1:
        raise _uncertain(request)
    return matches[0], True


def preview(host):
    if sys.platform != "darwin":
        return layout_setup.SAVED
    try:
        with open_guard.exclusive(direct_wire.wire.inbox()):
            pending = _pending()
            if pending:
                return _pending_preview(host, pending)
            _prepare(host)
            choices = _offers()
            _display(host, choices)
            if len(choices) == 1:
                return "Send the selected new prop to " + _label(choices[0])
            if choices:
                return "Choose the intended Layout scene, then click Send to Layout."
            return "Layout will open on Send to Layout if a verified destination is not running."
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise LinkError("Cannot verify Send to Layout. %s" % error) from error


def _wait(request):
    deadline = time.monotonic() + WAIT
    while True:
        result = direct_wire.receipt(request)
        if result is not None or time.monotonic() >= deadline:
            return result
        time.sleep(POLL)


def _same_prop(plan, request, committed=False):
    now, original = plan.client(), request["client"]
    if any(now[key] != original[key] for key in ("item", "name", "model", "materials")):
        raise LinkError("Restore the submitted prop and material before confirming Send to Layout")
    if original.get("placement") != now.get("placement"):
        raise LinkError("Restore the submitted prop placement before confirming Send to Layout")
    if original.get("document", now["document"]) != now["document"]:
        raise LinkError("Restore the submitted document and selection before confirming Send to Layout")
    if not committed and original["pid"] == os.getpid() and now["mark"] != original["mark"]:
        raise LinkError("Operandi history changed during the send. Restore the submitted document state before confirming")


def _prevent_duplicate(host, plan):
    """A native Undo of the link is not permission to add its prop again."""
    for original in direct_wire.completed_requests():
        known, current = original["client"], plan.client()
        same_item = all(known.get(key) == current[key] for key in ("item", "name"))
        same_document = known.get("document") == current["document"]
        same_model = known.get("model") == current["model"]
        undone_link = any(s.get("label") == "Update Layout links" for s in host.history()["redo"])
        if same_item and ((same_document or same_model) and known.get("pid") == os.getpid()
                          or same_model and undone_link):
            raise LinkError("A matching prop has already been sent to Layout. Restore its link with Redo or inspect the existing prop")


def _verify_result(plan, request, result):
    folder = Path(direct_wire.ticket_dir(request["ticket"]))
    model, scene = str(folder / "model.lwo"), str(folder / "verified.lws")
    batch = files.Batch()
    actual, raw = batch.read(model), batch.read(scene)
    if (lwo3.digest(actual) != request["sha"] or result.get("model_sha") != request["sha"]
            or lwo3.digest(raw) != result.get("shot_sha") or actual != plan.data):
        raise _uncertain(request)
    target = result.get("target", "")
    if not isinstance(target, str) or not re.fullmatch(r"1[0-9a-f]{7}", target):
        raise _uncertain(request)
    expected_placement = list(plan.placement) if plan.placement is not None else None
    if request.get("placement") != expected_placement:
        raise _uncertain(request)
    if expected_placement is not None:
        try:
            source = direct_wire.source_scene(request)
            if not source or batch.read(str(folder / "source.lws")) != source:
                raise _uncertain(request)
            validate_layout_placement(raw, target, (0., 0., 0.), expected_placement)
        except (ValueError, OSError) as error:
            raise LinkError(str(_uncertain(request)) + "\n" + str(error)) from error
    pivots = [value.hex() for value in layers.pivots(plan.data)]
    if len(pivots) != 1:
        raise _uncertain(request)
    record = object_link.Link(token=request["ticket"], ids=[plan.item], object=model,
                              pivots=pivots, targets=[target + ":1"],
                              local=lwo3.inspect(plan.data), remote=lwo3.inspect(actual),
                              native_materials=plan.native_materials)
    object_link.attach(record, scene, batch, raw)
    return record, batch


def _finish(host, plan, request, result, *, committed=False, destination=None):
    if not result:
        raise _uncertain(request)
    if result.get("status") == "refused":
        direct_wire.finish(request)
        raise LinkError(str(result.get("reason", "Layout refused the addition")))
    if result.get("status") == "recovery":
        raise LinkError(_recovery_notice(request, result))
    if result.get("status") not in ("added", "confirmed"):
        raise _uncertain(request)
    current = _prepare(host, committed=request["ticket"] if committed else None)
    _same_prop(current, request, committed)
    if plan != current:
        raise _uncertain(request)
    record, batch = _verify_result(current, request, result)
    # Pin the actual scene and object files until the one native tag edit.
    if _ready(host) != plan.mark:
        raise _uncertain(request)
    if committed:
        if object_link.selected_link(host).to_json() != record.to_json():
            raise _uncertain(request)
        batch.publish()
    else:
        revisions.publish(host, batch, [record], atomic=True)
    direct_wire.finish(request)
    chosen = destination if destination is not None else request
    cancel()
    from . import open_layout
    try:
        open_layout.adopt_direct(host, record, chosen["session"])
    except (LinkError, OSError, ValueError, getattr(host, "CommandError", LinkError)) as error:
        return ("Sent %s to %s. The verified link is saved in this document. "
                "Use Check Connection before updating. %s\n%s" %
                (plan.name, chosen["scene"], error, record.shot))
    return "Sent %s to %s. Update Layout reuses item %s.\nVerified shot copy  %s" % (
        plan.name, chosen["scene"], result["target"], record.shot)


def _confirm(host, request, window=""):
    original = direct_wire.receipt(request)
    if original and original.get("status") == "refused":
        # Layout authenticated a pre-mutation refusal. Neither a current
        # destination nor the old Native selection is needed to release it.
        direct_wire.finish(request)
        cancel()
        raise LinkError(str(original.get("reason", "Layout refused the addition")))
    committed = not selected_is_new(host)
    plan = _prepare(host, committed=request["ticket"] if committed else None)
    _same_prop(plan, request, committed)
    card, reviewed = _pending_destination(host, request, window)
    prior = direct_wire.pending_check(card)
    if prior:
        direct_wire.finish(prior)
    check = direct_wire.new_check(card, request, reviewed=True) if reviewed else direct_wire.new_check(card, request)
    try:
        result = _wait(check)
        if not result or result.get("status") != "confirmed":
            reason = (result or {}).get("reason")
            if original and original.get("status") == "recovery":
                detail = "\n" + str(reason) if reason else ""
                raise LinkError(_recovery_notice(request, original) + detail)
            if reason:
                raise LinkError(str(_uncertain(request)) + "\n" + str(reason))
            raise _uncertain(request)
        if len([offer for offer in _offers() if _identity(offer) == _identity(card)]) != 1:
            raise _uncertain(request)
        return _finish(host, plan, request, result, committed=committed, destination=card)
    finally:
        direct_wire.finish(check)


def _cancel(request):
    result = direct_wire.receipt(request)
    if result and result.get("status") == "refused":
        direct_wire.finish(request)
        cancel()
        return "Layout refused the addition before changing the scene. No send pending. " + str(result.get("reason", ""))
    if result and result.get("status") == "recovery":
        raise LinkError(_recovery_notice(request, result))
    if direct_wire.cancel(request):
        direct_wire.finish(request)
        cancel()
        return "Cancelled before Layout began the addition."
    raise _uncertain(request)


def _abandon(host, request, window):
    global _abandon_scope
    original = direct_wire.receipt(request)
    if not original or original.get("status") != "recovery":
        raise LinkError("Only a failed first send with an authenticated recovery receipt may be abandoned")
    for item in host.items():
        literal = (item.get("tags") or {}).get(object_link.TAG)
        if literal:
            try:
                value = json.loads(literal)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict) and value.get("token") == request["ticket"]:
                raise LinkError("The failed send has a native link. Verify it with Check Pending Send instead")
    if direct_wire.abandoned(request):
        direct_wire.complete_abandon(request)
    else:
        scope = (request["ticket"], request["mac"])
        if _abandon_scope != scope:
            return _abandon_preview(host, request)
        cards, _ = _abandonable(_offers(), request)
        previous = {_identity(card) for card in _windows if card}
        if previous != {_identity(card) for card in cards}:
            return "The Layout windows changed. " + _abandon_preview(host, request)
        chosen = _choice(window)
        if chosen is None:
            raise LinkError("Choose the intended new untitled Layout window first")
        card, = [candidate for candidate in cards if _identity(candidate) == _identity(chosen)]
        prior = direct_wire.pending_abandon(card)
        if prior:
            # Supersede a read-only check. Authorization and completion each
            # require its exact slot, so a late receipt cannot release the send.
            direct_wire.finish(prior)
        # The button explicitly acknowledges that the failed Layout scene
        # was discarded without saving. It only triggers a read-only check.
        check = direct_wire.new_abandon(card, request, acknowledged=True)
        try:
            result = _wait(check)
            if not result or result.get("status") != "empty" or result.get("empty") is not True:
                reason = (result or {}).get("reason", "Layout did not verify an empty untitled scene")
                raise LinkError(_recovery_notice(request, original) + "\n" + str(reason))
            direct_wire.complete_abandon(request, check)
        finally:
            direct_wire.finish(check)
    folder = direct_wire.ticket_dir(request["ticket"])
    cancel()
    return "Failed send released. You can send again.\nRecovery files kept  " + folder


def run(host, action, window="", *, launch=None):
    if sys.platform != "darwin":
        raise LinkError(layout_setup.SAVED)
    if action not in ACTIONS:
        raise LinkError("Unknown Send to Layout action")
    try:
        with open_guard.exclusive(direct_wire.wire.inbox()):
            pending = _pending()
            if pending:
                if action == "directConfirm":
                    return _confirm(host, pending, window)
                if action == "directPair":
                    return _pending_preview(host, pending)
                if action == "directCancel":
                    return _cancel(pending)
                if action == "directAbandon":
                    return _abandon(host, pending, window)
                original = direct_wire.receipt(pending)
                if original and original.get("status") == "recovery":
                    raise LinkError(_recovery_notice(pending, original))
                raise _uncertain(pending)
            if action == "directConfirm":
                return "No unconfirmed send to Layout."
            if action == "directAbandon":
                return "No failed first send is pending."
            if action == "directCancel":
                cancel()
                return "No send pending."
            if action == "directPair":
                _prepare(host)
                options = _offers()
                _display(host, options)
                return "Choose a Layout scene and click Send to Layout." if len(options) > 1 else (
                    "Send to " + _label(options[0]) if options else "Layout will open on Send to Layout.")
            plan = _prepare(host)
            _prevent_duplicate(host, plan)
            if not direct_wire.enabled():
                raise LinkError("Complete Copy Layout Setup before sending a new prop")
            card = _destination(host, window, launch)
            if plan.placement is not None and card.get("scene_import") != 1:
                raise LinkError("Install and enable the matching Layout companion for transformed props")
            # The launch/chooser has finished. Recheck Native selection and
            # history before the remote action, then make one durable request.
            if plan != _prepare(host):
                raise LinkError("The selected prop changed. Send again")
            if plan.placement is None:
                request = direct_wire.new_request(card, plan.data, client=plan.client())
            else:
                request = direct_wire.new_request(card, plan.data, client=plan.client(), placement=list(plan.placement))
            return _finish(host, plan, request, _wait(request))
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise LinkError("Cannot verify Send to Layout. %s" % error) from error
