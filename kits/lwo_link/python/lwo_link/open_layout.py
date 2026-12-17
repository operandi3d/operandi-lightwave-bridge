"""Request a single model update. No implicit send on Undo, save or restart."""
import importlib.util
import os
import re
from pathlib import Path
import time

from . import files, object_link, open_guard, open_model, revisions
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
_windows = []
LIVE = "lwo_link.live"
CHOOSE = "Choose a Layout window"
CHECK = "Review the destination with Check Connection first"


def cancel():
    _connected.clear()
    _previous.clear()
    _windows.clear()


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


def _options(record):
    target = _item(record)
    matches = list(wire.matches(record.shot, record.object, target))
    saved = _saved_name(record)
    if saved != record.shot:
        matches.extend(wire.matches(saved, record.object, target))
    if not matches:
        raise LinkError("No active match. If Layout is busy, let it finish and try again. " + PAIR)
    options = {}
    for card in matches:
        if "session" not in card:
            raise LinkError("Register the matching OperandiOpen.py, restart Layout and reconnect")
        session = wire.token(card["session"])
        _destination(record, card)
        if session in options or any(code[:8] == session[:8] for code in options):
            raise LinkError("Layout window codes overlap. Run Operandi Connect again")
        options[session] = card
    return options


def _verified(record, card):
    active = _destination(record, card)
    offered = record.shot if card["shot"] == wire.identity(record.shot) else active
    if (wire.identity(offered) != card["shot"]
            or card != wire.invite(card["key"], offered, record.object, _item(record),
                                   active, card["session"])
            or wire.digest(wire.read(record.shot)) != card["shot_sha"]):
        raise LinkError("The connected files changed. " + PAIR)
    return card


def _display(host, options, selected=None):
    # UIC-105. The chooser is populated only on an explicit check. Keep
    # the actual tickets behind the labels, never address a sorted index.
    cards = [options[k] for k in sorted(options)]
    labels = [c["session"][:8].upper() + "  " + c["active_name"] for c in cards]
    if len(cards) > 1:
        labels.insert(0, CHOOSE)
        cards.insert(0, None)
    _windows.clear()
    host.panel_choices(LIVE, "window", labels or ["Check Connection first"])
    host.panel_set(LIVE, "window", cards.index(selected) if selected else 0)
    _windows.extend(cards)


def _choice(window):
    if window in ("", None):
        return None
    index = int(window)
    return _windows[index] if 0 <= index < len(_windows) else None


def _pair(host, record, window):
    _connected.pop(record.token, None)
    picker = window not in ("", None)
    chosen = _choice(window)
    try:
        options = _options(record)
    except (LinkError, OSError, ValueError):
        if picker:
            _display(host, {})
        raise
    # A second match arriving after a single-window check must bring
    # up the chooser. Never carry a vanished choice to another window.
    if picker and chosen and (len(_windows) > 1 or len(options) == 1):
        if options.get(chosen["session"]) != chosen:
            _display(host, options)
            raise LinkError("The chosen Layout window changed. Choose again and check the connection")
        card = chosen
    elif len(options) > 1:
        if picker:
            _display(host, options)
        raise LinkError("Multiple Layout sessions match. In Send to Layout choose the code "
                        "shown by Operandi Connect, then click Check Connection")
    else:
        card = next(iter(options.values()))
    _verified(record, card)
    if picker:
        _display(host, options, card)
    _connected[record.token] = (record.to_json(), card, set(options))
    return ("Connected to Layout item %s.\n%s\n%s\n"
            "Move points, edit UVs or bevel the prop, then click Update Layout."
            % (_item(record), _destination(record, card), record.object))


def _checked(record, window):
    connection = _connected.get(record.token)
    if connection and connection[0] != record.to_json():
        raise LinkError("The link revision changed in Operandi. Restore it with Redo or "
                        "check the selected prop and reconnect. No update sent")
    options = _options(record)
    if not connection:
        raise LinkError(CHECK)
    _, card, approved = connection
    if not set(options).issubset(approved):
        raise LinkError("Layout windows changed. " + CHECK)
    if window not in ("", None) and _choice(window) != card:
        raise LinkError(CHECK)
    if options.get(card["session"]) != card:
        raise LinkError("The Layout connection changed. " + CHECK)
    return _verified(record, card)


def _follow(record, request):
    # A receipt proves a past transfer, never a new session. Even when
    # the same paths and item IDs were reopened, require another check.
    previous = request["invite"]
    try:
        options = _options(record)
        if set(options) != {previous.get("session")}:
            return False
        card = _verified(record, options[previous["session"]])
        if card["active"] != previous["active"]:
            return False
    except (LinkError, OSError, ValueError, KeyError):
        return False
    _connected[record.token] = (record.to_json(), card, set(options))
    for index, old in enumerate(_windows):
        if old == previous:
            _windows[index] = card
    return True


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


def _remove_owned(path, request):
    if os.path.lexists(path) and wire.load(path) == request:
        os.remove(path)


def _cleanup(pending, request):
    _remove_owned(pending, request)
    _remove_owned(wire.path(request["invite"]["key"], "request"), request)
    ticket = request["ticket"]
    for name in (wire.path(ticket, "model"),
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


def _link_set(record, following):
    # Only a digest crosses the application boundary. Pin ownership and
    # every follower, even if the reply arrives after a kit restart.
    links = [record.to_json(), *sorted(other.to_json() for other in following)]
    return wire.digest("\n".join(links).encode())


def _check_publication(host, request, pending):
    if wire.load(pending) != request:
        raise LinkError("A different update is pending. Click Check Last Update")
    chosen, following, _ = revisions._collect(host, "", "")
    # A previous preview pinned only the selected link. It can finish
    # safely when there are no other tags to advance.
    if "links" in request:
        matches = len(chosen) == 1 and _link_set(chosen[0], following) == request["links"]
    else:
        matches = (len(chosen) == 1 and not following
                   and wire.digest(chosen[0].to_json().encode()) == request["link"])
    if not matches:
        raise LinkError("The Operandi links changed while Layout was updating. Restore the "
                        "submitted links and selection, then click Check Last Update")
    _check_ready(host, chosen[0])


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
    _check_publication(host, request, pending)
    # Exactly one host edit. Never roll back an unrelated step recorded
    # by the artist while we were waiting for Layout.
    revisions.publish(host, batch, records, atomic=True)
    _cleanup(pending, request)
    if request.get("revert"):
        _previous.pop(record.token, None)
    else:
        _previous[record.token] = record
    _connected.pop(record.token, None)
    note = "" if _follow(new, request) else "\nCheck Connection before the next edit."
    if request.get("revert"):
        return ("Reverted the prop in Layout. Operandi edits are still here. "
                "Update Layout sends them again.\nVerified shot copy  " + shot + note)
    return ("Updated the open Layout prop %s in %s. Save both documents when ready.\n"
            % (_item(record), active_name) +
            "Verified shot copy  " + shot + note)


def _request(host, plan, pending, window, revert=False):
    record = plan.record
    card = _checked(record, window)
    if len(plan.data) > wire.MAX_MODEL:
        raise LinkError("Model exceeds 128 MiB. Use a saved revision")
    ticket = wire.new_id()
    staged = wire.path(ticket, "model")
    request = dict(version=wire.VERSION, ticket=ticket, invite=card, sent=time.time(), revert=revert,
                   sha=wire.digest(plan.data), link=wire.digest(record.to_json().encode()),
                   links=_link_set(record, plan.following))
    wire.message(pending, request)
    try:
        if revert:
            wire.publish(wire.path(ticket, "prior"), _previous[record.token].to_json().encode())
        wire.publish(staged, plan.data)
        wire.message(wire.path(card["key"], "request"), request)
    except Exception:
        _remove_owned(pending, request)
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


def run(host, action, window=""):
    with open_guard.exclusive(wire.inbox()):
        return _run(host, action, window)


def _run(host, action, window):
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
            return _finish(host, plan, request, pending, result)
        if action == "openPair":
            return _pair(host, record, window)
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
            if action != "openSend":
                raise
            _checked(record, window)
            return "Up to date with the last verified model. No update sent."
        revisions.require_atomic_tags(host, (record, *plan.following))
        _check_ready(host, record)
        return _request(host, plan, pending, window, revert=action == "openRevert")
    except (KeyError, ValueError, TypeError) as exc:
        raise LinkError("Cannot verify the open Layout connection. %s" % exc) from exc
