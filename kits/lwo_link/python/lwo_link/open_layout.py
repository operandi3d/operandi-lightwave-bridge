"""Request a single model update. No implicit send on Undo, save or restart."""
import importlib.util
import os
import re
from pathlib import Path
import time

from . import files, object_link, open_model, revisions
from .lwo3 import LinkError

# Share the receipt format with the companion without loading the Layout SDK.
_path = Path(__file__).resolve().parents[2] / "layout" / "operandi_wire.py"
_spec = importlib.util.spec_from_file_location("operandi_wire", _path)
wire = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wire)

ACTIONS = ("openPair", "openSend", "openConfirm", "openCancel", "openRevert")
PAIR = "Select the prop in Layout and run Operandi Connect, then Check Connection here"
POLL = 0.05
WAIT = 4.0
_connected = {}
_previous = {}


def cancel():
    _connected.clear()
    _previous.clear()


def _item(record):
    if len(record.ids) != 1 or not record.shot or len(record.targets) != 1:
        raise LinkError("Choose a single linked prop with one layer in one saved shot")
    target, _, layer = record.targets[0].partition(":")
    if layer != "1":
        raise LinkError("Only the first layer of a single-layer prop can update the open shot")
    return target


def _saved_name(record):
    # The artist may save the open shot under its original name. Only a
    # matching pair of verified revision names can refer back to it.
    match = re.search(r"-op-([0-9a-f]{32})[.]lws\Z", record.shot)
    if match and record.object.endswith("-op-" + match[1] + ".lwo"):
        return record.shot[:match.start()] + ".lws"
    return record.shot


def _destination(record, card):
    # A verified copy can itself be open. Later sends rotate the copy's
    # ticket but must still refer to that same window in this same folder.
    label = card["active_name"]
    if os.path.basename(label) == label:
        active = os.path.join(os.path.dirname(record.shot), label)
        if (wire.sibling(active, card["key"], "lws") == wire.sibling(record.shot, card["key"], "lws")
                and wire.identity(active) == card["active"]):
            return active
    raise LinkError("Layout changed the active scene. " + PAIR)


def _find(record):
    target = _item(record)
    options = list(wire.matches(record.shot, record.object, target))
    saved = _saved_name(record)
    if saved != record.shot:
        options.extend(wire.matches(saved, record.object, target))
    if len(options) > 1:
        raise LinkError("Multiple Layout sessions match. Disconnect the other shot and check again")
    if not options:
        raise LinkError(PAIR)
    card = options[0]
    active = _destination(record, card)
    offered = record.shot if card["shot"] == wire.identity(record.shot) else active
    if (wire.identity(offered) != card["shot"]
            or card != wire.invite(card["key"], offered, record.object, target, active)
            or wire.digest(wire.read(record.shot)) != card["shot_sha"]):
        raise LinkError("The connected files changed. " + PAIR)
    return card


def _pair(record):
    card = _find(record)
    _connected[record.token] = (record.to_json(), card)
    return ("Connected to Layout item %s.\n%s\n%s\n"
            "Move points, edit UVs or bevel the prop, then click Update Layout."
            % (_item(record), _destination(record, card), record.object))


def _check_ready(host, record):
    # Dispatch the exact, existing tag through the same editing guard as
    # the eventual commit. A live tool must refuse before we touch Layout.
    item = record.ids[0]
    literal = host.tag(item, object_link.TAG)
    mark = host.history()["mark"]
    host.set_tag(item, object_link.TAG, literal)
    if mark != host.history()["mark"] or host.tag(item, object_link.TAG) != literal:
        raise LinkError("Finish the active tool before updating Layout")


def _wait(path):
    deadline = time.monotonic() + WAIT
    while not os.path.lexists(path) and time.monotonic() < deadline:
        time.sleep(POLL)


def _unconfirmed(record, ticket):
    backup = wire.sibling(record.shot, ticket, "lws")[:-4] + "-before.lws"
    return LinkError("Update unconfirmed. Do not resend. Click Check Last Update. "
                     "If the swap began, the recovery copy is " + backup)


def _cleanup(pending, request):
    os.remove(pending)
    ticket = request["ticket"]
    for name in (wire.path(ticket, "model"), wire.path(request["invite"]["key"], "request"),
                 wire.path(ticket, "reply"), wire.path(ticket, "verified"), wire.path(ticket, "prior")):
        try:
            os.remove(name)
        except OSError:
            pass


def _receipt(record, request, pending, confirm):
    ticket = wire.token(request["ticket"])
    answer = wire.path(ticket, "reply")
    if confirm and not os.path.lexists(answer):
        answer = wire.path(ticket, "verified")
    if not os.path.lexists(answer):
        raise _unconfirmed(record, ticket)
    result = wire.load(answer)
    if result.get("key") != request["invite"]["key"] or result.get("ticket") != ticket:
        raise _unconfirmed(record, ticket)
    if result.get("status") in ("refused", "recovery"):
        _cleanup(pending, request)
        _connected.pop(record.token, None)
        raise LinkError(str(result.get("reason", "Update refused")) + ". Check Connection again")
    if result.get("status") != "updated":
        raise _unconfirmed(record, ticket)
    return result


def _finish(host, plan, request, pending, result):
    record = plan.record
    ticket = request["ticket"]
    shot = wire.sibling(record.shot, ticket, "lws")
    model = wire.sibling(record.object, ticket, "lwo")
    active_name = request["invite"]["active_name"]
    batch = files.Batch()
    raw = batch.read(model)
    scene = batch.read(shot)
    if wire.digest(raw) != result["model_sha"] or wire.digest(scene) != result["shot_sha"]:
        raise _unconfirmed(record, ticket)
    new = plan.next_link(model, shot, published=raw)
    records = [new, *plan.following]
    for other in records:
        object_link.attach(other, shot, batch, scene)
    for source, expected in plan.inputs.items():
        batch.watch(source, expected)
    files.all_or_nothing(host, lambda: revisions.publish(host, batch, records))
    _cleanup(pending, request)
    if request.get("revert"):
        _previous.pop(record.token, None)
    else:
        _previous[record.token] = record
    _connected.pop(record.token, None)
    # The open scene keeps its name. The verified SaveSceneCopy tracks this
    # exact revision even if Layout hasn't yet saved its current changes.
    try:
        card = _find(new)
        if card["active"] == request["invite"]["active"]:
            _connected[new.token] = (new.to_json(), card)
    except (LinkError, OSError, ValueError):
        pass
    if request.get("revert"):
        return ("Reverted the prop in Layout. Operandi edits are still here. "
                "Update Layout sends them again.\nVerified shot copy  " + shot)
    return ("Updated the open Layout prop %s in %s. Save both documents when ready.\n"
            % (_item(record), active_name) +
            "Verified shot copy  " + shot)


def _request(host, plan, pending, revert=False):
    record = plan.record
    card = _find(record)
    if _connected.get(record.token) != (record.to_json(), card):
        raise LinkError("Review the destination with Check Connection first")
    if len(plan.data) > wire.MAX_MODEL:
        raise LinkError("Model exceeds 128 MiB. Use a saved revision")
    ticket = wire.new_id()
    staged = wire.path(ticket, "model")
    request = dict(version=wire.VERSION, ticket=ticket, invite=card, sent=time.time(), revert=revert,
                   sha=wire.digest(plan.data), link=wire.digest(record.to_json().encode()))
    wire.message(pending, request)
    try:
        if revert:
            wire.publish(wire.path(ticket, "prior"), _previous[record.token].to_json().encode())
        wire.publish(staged, plan.data)
        wire.message(wire.path(card["key"], "request"), request)
    except Exception:
        os.remove(pending)
        raise
    _wait(wire.path(ticket, "reply"))
    return _finish(host, plan, request, pending, _receipt(record, request, pending, False))


def _cancel_pending(record, request, pending):
    ticket = wire.token(request["ticket"])
    flag = wire.path(ticket, "cancel")
    if not os.path.lexists(flag):
        wire.message(flag, dict(version=1, ticket=ticket))
    # The companion claims the ticket before checking the flag. Once the
    # flag exists any future claim must refuse, even if Layout is paused.
    if os.path.lexists(wire.path(ticket, "claimed")) or os.path.lexists(wire.path(ticket, "reply")):
        return "The update may have started. Click Check Last Update before resending."
    _cleanup(pending, request)
    _connected.pop(record.token, None)
    return "Cancelled before Layout started. Use Check Connection to try again."


def _prepare(host, record, revert):
    if revert:
        previous = _previous.get(record.token)
        if not previous:
            raise LinkError("No previous update to revert in this session")
        return open_model.prepare_restore(host, record.ids, previous)
    return open_model.prepare(host, record.ids)


def run(host, action):
    try:
        record = object_link.selected_link(host)
        _item(record)
        pending = wire.path(record.token, "pending")
        if os.path.lexists(pending):
            request = wire.load(pending)
            ticket = wire.token(request["ticket"])
            if action == "openCancel":
                return _cancel_pending(record, request, pending)
            if action != "openConfirm":
                raise _unconfirmed(record, ticket)
            if wire.digest(record.to_json().encode()) != request["link"]:
                raise _unconfirmed(record, ticket)
            result = _receipt(record, request, pending, True)
            if request.get("revert"):
                prior = wire.read(wire.path(ticket, "prior")).decode()
                plan = open_model.prepare_restore(host, record.ids, object_link.Link.from_json(prior))
            else:
                plan = _prepare(host, record, False)
            if wire.digest(plan.data) != request["sha"]:
                raise LinkError("The model changed before confirmation. Restore the submitted model first")
            _check_ready(host, record)
            return _finish(host, plan, request, pending, result)
        if action == "openPair":
            return _pair(record)
        if action == "openCancel":
            _connected.pop(record.token, None)
            return "Connection check cleared. No update pending."
        if action == "openConfirm":
            return "No unconfirmed update for this link."
        if action not in ("openSend", "openRevert"):
            raise LinkError("Unknown open shot action")
        try:
            plan = _prepare(host, record, action == "openRevert")
        except open_model.Unchanged:
            if action != "openSend" or _connected.get(record.token) != (record.to_json(), _find(record)):
                raise LinkError("Review the destination with Check Connection first")
            return "Up to date with the last verified model. No update sent."
        _check_ready(host, record)
        return _request(host, plan, pending, revert=action == "openRevert")
    except (KeyError, ValueError, TypeError) as exc:
        raise LinkError("Cannot verify the open Layout connection. %s" % exc) from exc
