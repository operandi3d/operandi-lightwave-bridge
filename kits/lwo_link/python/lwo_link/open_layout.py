"""Request a single model update. No implicit send on Undo, save or restart."""
import importlib.util
import json
import os
import re
from pathlib import Path
import sys
import time

from . import files, layout_setup, object_link, open_guard, open_model, revisions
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
_reviewed = {}
_windows = []
LIVE = "lwo_link.live"
CHOOSE = "Choose a Layout window"
CHECK = "Review the destination with Check Connection first"


def cancel():
    _connected.clear()
    _previous.clear()
    _reviewed.clear()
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
    if card.get("direct") == 1:
        # A private companion snapshot belongs to a live scene generation,
        # including an untitled scene. The signed generation is the address.
        from . import direct_send
        if not direct_send.direct_wire.enabled():
            raise LinkError("Send to Layout is disabled. Enable the companion before checking the connection")
        matches = [offer for offer in direct_send.direct_wire.offers()
                   if offer["session"] == card["session"] and offer["generation"] == card["active"]
                   and offer["scene"] == card["active_name"]]
        if len(matches) != 1:
            raise LinkError("The Layout scene changed. Check the destination again")
        return card["active_name"]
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
        raise LinkError("No active match. " + PAIR + ".\n"
                        "First use on Mac? Click Copy Layout Setup in Send to Layout.")
    options = {}
    for card in matches:
        if "session" not in card or card.get("live_check") != 1:
            raise LinkError("Register the matching OperandiOpen.py, restart Layout and reconnect")
        session = wire.token(card["session"])
        _destination(record, card)
        if session in options or any(code[:8] == session[:8] for code in options):
            raise LinkError("Layout window codes overlap. Run Operandi Connect again")
        options[session] = card
    return options


def _verified(record, card, live_scene=None):
    active = _destination(record, card)
    if card.get("direct") == 1:
        if card != wire.private_invite(card["key"], record.shot, record.object, _item(record),
                                       active, card["session"], card["active"]):
            raise LinkError("The private Layout link changed. Check the connection")
        return card
    offered = record.shot if card["shot"] == wire.identity(record.shot) else active
    if (wire.identity(offered) != card["shot"]
            or card != wire.invite(card["key"], offered, record.object, _item(record),
                                   active, card["session"])
            or wire.digest(wire.read(record.shot)) not in (card["shot_sha"], live_scene)):
        raise LinkError("The connected files changed. " + PAIR)
    return card


def _display(host, options, selected=None):
    # UIC-105. Both the menu and Check Connection refresh the chooser. Keep
    # the actual tickets behind the labels, never address a sorted index.
    cards = [options[k] for k in sorted(options)]
    labels = [c["session"][:8].upper() + "  " + c["active_name"] for c in cards]
    if len(cards) > 1:
        labels.insert(0, CHOOSE)
        cards.insert(0, None)
    _windows.clear()
    host.panel_choices(LIVE, "window", labels or ["Waiting for Layout"])
    host.panel_set(LIVE, "window", cards.index(selected) if selected else 0)
    _windows.extend(cards)


def _choice(window):
    if window in ("", None):
        return None
    index = int(window)
    return _windows[index] if 0 <= index < len(_windows) else None


def _destination_message(record, card):
    return ("Connected to Layout item %s.\n%s\n%s\n"
            "Finish your edit, then click Update Layout."
            % (_item(record), _destination(record, card), record.object))


def adopt_direct(host, record, session):
    """Remember only the live companion that independently verified the first send."""
    options = _options(record)
    card = options.get(session)
    if card is None or card.get("direct") != 1:
        raise LinkError("The added prop has been linked, but Layout's connection changed")
    _verified(record, card)
    _connected[record.token] = (record.to_json(), card, {session}, None)
    _display(host, {session: card}, card)
    return _destination_message(record, card)


def preview(host):
    """Read the invitation on palette open. Never enter receipt handling here."""
    if sys.platform != "darwin":
        return layout_setup.SAVED
    try:
        record = object_link.selected_link(host, missing=(
            "Select a linked mesh and click Check Connection. "
            "For a new model, choose New Layout Scene.\n"
            "First use on Mac? Click Copy Layout Setup."))
        _item(record)
        from . import direct_send
        if direct_send.has_pending(record):
            return "Send unconfirmed. Click Check Pending Send before updating Layout."
        with open_guard.exclusive(wire.inbox()):
            if os.path.lexists(wire.path(record.token, "pending")):
                return "Update unconfirmed. Click Check Last Update before sending again."
            _display(host, {})
            if record.token in _connected:
                # Reopening the palette must not switch a previously reviewed
                # window, accept a rewound link or discard live recovery proof.
                card = _checked(record, None, palette=host)
                return _destination_message(record, card)
            return _pair(host, record, 0)
    except (KeyError, ValueError, TypeError) as error:
        raise LinkError("Cannot verify the open Layout connection. %s" % error) from error


def _pair(host, record, window):
    _connected.pop(record.token, None)
    picker = window not in ("", None)
    chosen = _choice(window)
    try:
        options = _options(record)
    except (LinkError, OSError, ValueError):
        from . import direct_send
        if direct_send.is_direct(record):
            return direct_send.adopt_revision(host, record, window)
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
    _connected[record.token] = (record.to_json(), card, set(options), None)
    return _destination_message(record, card)


def _checked(record, window, *, palette=None):
    connection = _connected.get(record.token)
    if connection and connection[0] != record.to_json():
        raise LinkError("The link revision changed in Operandi. Restore it with Redo or "
                        "check the selected prop and reconnect. No update sent")
    options = _options(record)
    if not connection:
        raise LinkError(CHECK)
    _, card, approved, live_scene = connection
    if not set(options).issubset(approved):
        if palette is not None and len(options) > 1:
            _display(palette, options)
        raise LinkError("Layout windows changed. " + CHECK)
    if window not in ("", None) and _choice(window) != card:
        raise LinkError(CHECK)
    if options.get(card["session"]) != card:
        raise LinkError("The Layout connection changed. " + CHECK)
    _verified(record, card, live_scene)
    if palette is not None:
        _display(palette, options, card)
    return card


def _successor(record, request):
    # Historical receipts alone cannot authorize either a link change or
    # another send. A restarted window needs an explicit, separate review.
    previous = request["invite"]
    reviewed = _reviewed.get(request["ticket"])
    options = _options(record)
    if len(options) == 1:
        card = next(iter(options.values()))
        if reviewed and reviewed[0] == card:
            return _verified(record, card, reviewed[1])
        if (not reviewed and card["session"] == previous["session"]
                and card["active"] == previous["active"]):
            return _verified(record, card)
    raise LinkError("Update unconfirmed. The Layout window changed. Check Connection "
                    "on the verified prop, then click Check Last Update")


def _follow(record, request, card):
    reviewed = _reviewed.pop(request["ticket"], None)
    live_scene = reviewed[1] if reviewed else None
    _connected[record.token] = (record.to_json(), card, {card["session"]}, live_scene)
    for index, old in enumerate(_windows):
        if old == request["invite"]:
            _windows[index] = card


def _check_ready(host, record):
    # A no-op item edit may yield a live tool under UIC-307. Use the
    # same read-only readiness proof as the first send.
    item = record.ids[0]
    literal = host.tag(item, object_link.TAG)
    mark = host.history()["mark"]
    open_guard.require_idle(host)
    if mark != host.history()["mark"] or host.tag(item, object_link.TAG) != literal:
        raise LinkError("Finish the active tool before updating Layout")
    if object_link.Link.from_json(literal).to_json() != record.to_json():
        raise LinkError("The Operandi link changed while checking the update. Send again")
    return mark


def _wait_for_file(path):
    deadline = time.monotonic() + WAIT
    while not os.path.lexists(path) and time.monotonic() < deadline:
        time.sleep(POLL)


def _wait(ticket):
    _wait_for_file(wire.path(ticket, "reply"))


def _probe(record, card):
    # One disposable nonce, independent of the swap ticket. Only Layout
    # can attest to the current item and its unsaved mesh at this moment.
    ticket = wire.new_id()
    question = wire.path(card["key"], "probe")
    answer = wire.path(ticket, "checked")
    challenge = dict(version=wire.VERSION, ticket=ticket, invite=card, sent=time.time())
    wire.message(question, challenge)
    try:
        _wait_for_file(answer)
        if not os.path.lexists(answer):
            raise LinkError("Layout did not verify the live prop. Let Layout finish and check again")
        result = wire.load(answer)
        if result.get("ticket") != ticket or result.get("key") != card["key"]:
            raise LinkError("Layout returned a different verification. Check the connection")
        _remove_owned(answer, result)
        if result.get("status") != "current":
            raise LinkError("Layout could not verify the live prop. " + str(result.get("reason", "")))
        if _options(record).get(card["session"]) != card:
            raise LinkError("The Layout window changed during verification. " + CHECK)
        # A reconnection may advertise an older saved shot. Only the
        # exact live scene verified beside this model can bridge that gap.
        live_scene = result.get("live_scene")
        _verified(record, card, live_scene)
        return live_scene
    finally:
        _remove_owned(question, challenge)


def _input_digest(plan):
    inputs = sorted((wire.identity(path), digest) for path, digest in plan.inputs.items())
    return wire.digest(json.dumps(inputs, separators=(",", ":")).encode("ascii"))


def _check_followers(following):
    for other in following:
        if os.path.lexists(wire.path(other.token, "pending")):
            raise LinkError("Another linked model has an unconfirmed Layout update. "
                            "Select it and click Check Last Update first")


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
    _check_followers(following)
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


def _finish(host, plan, request, pending, result, *, delayed=False, review=False, window=""):
    record = plan.record
    ticket = request["ticket"]
    shot = wire.sibling(record.shot, ticket, "lws")
    model = wire.sibling(record.object, ticket, "lwo")
    # Older requests contain only the original object and shot hashes.
    inputs = request.get("inputs")
    if inputs is None:
        old = request["invite"]
        unchanged = (plan.inputs == {record.shot: old["shot_sha"], record.object: old["model_sha"]})
    else:
        unchanged = inputs == _input_digest(plan)
    if not unchanged:
        raise LinkError("Source changed during transfer. Check the original files and recovery "
                        "pair before confirming this update")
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
    if review:
        try:
            options = _options(new)
        except (LinkError, OSError, ValueError):
            from . import direct_send
            if (not direct_send.is_direct(new)
                    or any(wire.matches(new.shot, new.object, _item(new)))):
                raise
            # Only deliberate Check Connection may establish a new window
            # for this verified pending revision. The old native tag remains
            # authoritative until the separate confirmation below.
            session = direct_send.recheck_revision(host, new, window, record)
            options = _options(new)
            if session not in options or options[session].get("direct") != 1:
                raise _unconfirmed(record, ticket)
        if len(options) != 1:
            raise LinkError("Keep only the intended updated Layout window connected for recovery")
        card = next(iter(options.values()))
        live_scene = _probe(new, card)
        _reviewed[ticket] = (card, live_scene)
        if window not in ("", None):
            _display(host, options, card)
        return ("Check Layout window %s, item %s. If correct, click Check Last Update.\n%s\n%s"
                % (card["session"][:8].upper(), _item(new), _destination(new, card), model))
    card = _successor(new, request)
    if delayed:
        _probe(new, card)
        if _successor(new, request) != card:
            raise _unconfirmed(record, ticket)
        _check_publication(host, request, pending)
    # Exactly one host edit. Never roll back an unrelated step recorded
    # by the artist while we were waiting for Layout.
    revisions.publish(host, batch, records, atomic=True)
    _cleanup(pending, request)
    if request.get("revert"):
        _previous.pop(record.token, None)
    else:
        _previous[record.token] = record
    _follow(new, request, card)
    if request.get("revert"):
        return ("Reverted the prop in Layout. Operandi edits are still here. "
                "Update Layout sends them again.\nVerified shot copy  " + shot)
    return ("Updated the open Layout prop %s in %s. Save both documents when ready.\n"
            % (_item(record), card["active_name"]) +
            "Verified shot copy  " + shot)


def _request(host, plan, pending, window, revert=False):
    record = plan.record
    card = _checked(record, window)
    _check_followers(plan.following)
    if len(plan.data) > wire.MAX_MODEL:
        raise LinkError("Model exceeds 128 MiB. Use a saved revision")
    ticket = wire.new_id()
    staged = wire.path(ticket, "model")
    request = dict(version=wire.VERSION, ticket=ticket, invite=card, sent=time.time(), revert=revert,
                   sha=wire.digest(plan.data), link=wire.digest(record.to_json().encode()),
                   links=_link_set(record, plan.following), inputs=_input_digest(plan))
    wire.message(pending, request)
    try:
        if revert:
            wire.publish(wire.path(ticket, "prior"), _previous[record.token].to_json().encode())
        wire.publish(staged, plan.data)
        wire.message(wire.path(card["key"], "request"), request)
    except Exception:
        _remove_owned(pending, request)
        raise
    _wait(ticket)
    return _finish(host, plan, request, pending, _receipt(record, request, pending, False))


def _clear_abandoned(record, request, pending):
    # Never release an ambiguous claim on elapsed time alone. An explicit
    # cancel is safe only with a new connection to the exact original and
    # proof that the previous worker cannot still be inside the swap.
    old = request["invite"]
    ticket = request["ticket"]
    if (old.get("live_check") != 1 or time.time() - request["sent"] <= wire.EXPIRY
            or wire.digest(record.to_json().encode()) != request["link"]):
        raise _unconfirmed(record, ticket)
    with wire.hold_claim(ticket):
        options = _options(record)
        if len(options) != 1:
            raise LinkError("Reconnect only the original Layout window before cancelling")
        card = _verified(record, next(iter(options.values())))
        fields = ("active", "model", "model_sha", "model_id", "shot", "shot_sha", "shot_id", "target")
        if card["session"] == old["session"] or any(card[k] != old[k] for k in fields):
            raise LinkError("Reconnect the unchanged original prop in Layout before cancelling")
        new_model = wire.sibling(record.object, ticket, "lwo")
        new_shot = wire.sibling(record.shot, ticket, "lws")
        for path in (new_shot, record.shot, _saved_name(record)):
            if any(wire.matches(path, new_model, _item(record))):
                raise LinkError("An updated Layout prop is still connected. Check Last Update first")
        _probe(record, card)
        # Preserve all evidence and any generated pairs, even if the open
        # window was restored manually after an interrupted replacement.
        _remove_owned(wire.path(old["key"], "request"), request)
        _remove_owned(pending, request)
    _connected.pop(record.token, None)
    _reviewed.pop(ticket, None)
    return ("Original Layout prop verified. Cleared the pending request. "
            "Keep the recovery copies and check the connection before updating.")


def _cancel_pending(record, request, pending):
    ticket = wire.token(request["ticket"])
    flag = wire.path(ticket, "cancel")
    if not os.path.lexists(flag):
        wire.message(flag, dict(version=1, ticket=ticket))
    # The companion claims the ticket before checking the flag. Once the
    # flag exists any future claim must refuse, even if Layout is paused.
    if os.path.lexists(wire.path(ticket, "claimed")):
        if time.time() - request["sent"] > wire.EXPIRY:
            try:
                return _clear_abandoned(record, request, pending)
            except OSError:
                raise LinkError("Layout may still be applying this update. Click Check Last Update")
        return "The update may have started. Click Check Last Update before resending."
    if any(os.path.lexists(wire.path(ticket, ext)) for ext in ("reply", "verified")):
        raise _unconfirmed(record, ticket)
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
        from . import direct_send
        if direct_send.has_pending(record):
            raise LinkError("Send unconfirmed. Click Check Pending Send before updating Layout")
        pending = wire.path(record.token, "pending")
        if os.path.lexists(pending):
            request = wire.load(pending)
            ticket = wire.token(request["ticket"])
            if action == "openCancel":
                return _cancel_pending(record, request, pending)
            if action not in ("openConfirm", "openPair"):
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
            return _finish(host, plan, request, pending, result, delayed=True,
                           review=action == "openPair", window=window)
        if action == "openPair":
            return _pair(host, record, window)
        if action == "openCancel":
            _connected.pop(record.token, None)
            return "Connection check cleared. No update pending."
        if action == "openConfirm":
            return "No unconfirmed update for this link."
        if action not in ("openSend", "openRevert"):
            raise LinkError("Unknown open shot action")
        mark = _check_ready(host, record)
        try:
            plan = _prepare(host, record, action == "openRevert")
        except open_model.Unchanged:
            if action != "openSend":
                raise
            if _check_ready(host, record) != mark:
                raise LinkError("The Operandi document changed while checking the update. Send again")
            _probe(record, _checked(record, window))
            return "Up to date with the last verified model. No update sent."
        revisions.require_atomic_tags(host, (record, *plan.following))
        if _check_ready(host, record) != mark:
            raise LinkError("The Operandi document changed while checking the update. Send again")
        return _request(host, plan, pending, window, revert=action == "openRevert")
    except (KeyError, ValueError, TypeError) as exc:
        raise LinkError("Cannot verify the open Layout connection. %s" % exc) from exc
