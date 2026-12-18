"""Authenticated local first-send transport, shared by Layout and the kit.

This protocol has no command or destination path supplied by a caller. The
companion derives all paths from a random ticket in a private inbox. The
one-time credential is provisioned by an explicit kit setup action. This is
an intra-user trust boundary: software with access to the user's private
files already has the same authority as the kit.
"""
from __future__ import absolute_import

from contextlib import contextmanager
import errno
import hashlib
import hmac
import json
import os
import re
import stat
import subprocess
import tempfile
import time

import operandi_wire as wire
import operandi_direct_scene as scene_source

VERSION = 1
IDENTITY = ("session", "generation", "scene", "pid", "start")
_KEY_BYTES = 32
_MAX_LABEL = 1024
_SECRET = "trust.key"
_SELF_START = {}
_TARGET = re.compile(r"^1[0-9a-f]{7}\Z")
_SHA = re.compile(r"^[0-9a-f]{64}\Z")


def _private_directory(name):
    if not os.path.lexists(name):
        try:
            os.mkdir(name, 0o700)
        except OSError:
            if not os.path.isdir(name):
                raise
    info = os.lstat(name)
    if (not stat.S_ISDIR(info.st_mode) or os.path.islink(name)
            or os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError("Use a private local Layout inbox")
    return name


def root():
    return _private_directory(os.path.join(wire.inbox(), "direct-v1"))


def ticket_dir(ticket):
    """Return the durable, private workspace of an existing random ticket."""
    name = os.path.join(root(), wire.token(ticket))
    if not os.path.isdir(name):
        raise ValueError("The Layout transfer workspace is missing")
    return _private_directory(name)


def _file(ticket, name):
    return os.path.join(ticket_dir(ticket), name)


def _slot(session, action):
    return os.path.join(root(), wire.token(session) + "." + action)


def _secret():
    name = os.path.join(root(), _SECRET)
    if not os.path.isfile(name) or os.path.islink(name):
        raise ValueError("Set up Send to Layout once before connecting")
    info = os.lstat(name)
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("The Layout connection credential is not private")
    secret = wire.read(name, _KEY_BYTES)
    if len(secret) != _KEY_BYTES:
        raise ValueError("Invalid Layout connection credential")
    return secret


def initialize():
    """Provision trust on explicit setup, without rotating another session's key."""
    name = os.path.join(root(), _SECRET)
    if not os.path.lexists(name):
        try:
            wire.publish(name, os.urandom(_KEY_BYTES))
        except (ValueError, OSError):
            if not os.path.lexists(name):
                raise
    _secret()


def mark_enabled():
    """Record that the explicitly configured companion actually started."""
    name = os.path.join(root(), "enabled.json")
    if not os.path.lexists(name):
        wire.message(name, _signed("enabled", {}))
    _read(name, "enabled")


def mark_disabled():
    """Explicitly opt out of startup delivery, preserving credentials and evidence."""
    name = os.path.join(root(), "enabled.json")
    if os.path.lexists(name):
        _read(name, "enabled")
        os.remove(name)


def enabled():
    name = os.path.join(root(), "enabled.json")
    if not os.path.lexists(name):
        return False
    _read(name, "enabled")
    return True


def _canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _signed(kind, fields):
    data = dict(fields, version=VERSION, kind=kind)
    data["mac"] = hmac.new(_secret(), _canonical(data), hashlib.sha256).hexdigest()
    return data


def _verify(record, kind):
    if not isinstance(record, dict) or record.get("kind") != kind or record.get("version") != VERSION:
        raise ValueError("Unexpected Layout transfer record")
    fields = dict(record)
    supplied = fields.pop("mac", None)
    if not isinstance(supplied, (str, type(u""))) or len(supplied) != 64:
        raise ValueError("Missing Layout transfer authentication")
    expected = hmac.new(_secret(), _canonical(fields), hashlib.sha256).hexdigest()
    # Python 2's compare_digest accepts bytes rather than decoded JSON unicode.
    if not hmac.compare_digest(supplied.encode("ascii"), expected.encode("ascii")):
        raise ValueError("Layout transfer authentication failed")
    return record


def _read(name, kind):
    return _verify(wire.load(name), kind)


def _replace(name, record):
    """Atomically refresh an advertisement in the same private directory."""
    if os.path.islink(name):
        raise ValueError("Layout advertisement was redirected")
    raw = _canonical(record)
    if len(raw) > wire.MAX_MESSAGE:
        raise ValueError("Layout advertisement is too large")
    temp = tempfile.NamedTemporaryFile(dir=root(), prefix=".ad-", delete=False)
    try:
        with temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        # Only macOS has interactive approval. Windows supports pure wire tests.
        replace = getattr(os, "replace", os.rename)
        replace(temp.name, name)
    finally:
        if os.path.exists(temp.name):
            os.remove(temp.name)


def process_start(pid):
    """Same-user Darwin process identity, with PID reuse checked by start time."""
    if not isinstance(pid, int) or pid <= 0:
        raise ValueError("Invalid Layout process identifier")
    if os.name == "nt":
        # Windows live sends are disabled until independent desktop testing.
        if pid != os.getpid():
            return None
        return "local-test-process"
    if pid == os.getpid() and pid in _SELF_START:
        return _SELF_START[pid]
    environment = dict(os.environ, LC_ALL="C")
    try:
        stamp = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "lstart="],
                                        env=environment).decode("ascii").strip() or None
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return None
    if pid == os.getpid() and stamp:
        _SELF_START[pid] = stamp
    return stamp


def _identity(card):
    return tuple(card[k] for k in IDENTITY)


def _alive(card):
    return process_start(card["pid"]) == card["start"]


def _fresh(card):
    return -1 <= time.time() - card["seen"] <= wire.STALE


def advertise(session, generation, scene, scene_import=True, abandon_empty=False):
    """Publish the identity of the current scene generation on the UI thread."""
    wire.token(session)
    wire.token(generation)
    if (not isinstance(scene, (str, type(u""))) or not scene or len(scene) > _MAX_LABEL
            or any(ord(char) < 32 for char in scene)):
        raise ValueError("Invalid Layout scene label")
    pid = os.getpid()
    start = process_start(pid)
    if not start:
        raise ValueError("Cannot identify the Layout process")
    fields = dict(session=session, generation=generation, scene=scene,
                  pid=pid, start=start, seen=time.time())
    if scene_import:
        fields["scene_import"] = 1
    if abandon_empty:
        fields["abandon_empty"] = 1
    card = _signed("offer", fields)
    _replace(_slot(session, "direct"), card)
    return card


def _current(offer, fresh=True):
    _verify(offer, "offer")
    card = _read(_slot(offer["session"], "direct"), "offer")
    if (_identity(card) != _identity(offer) or not _alive(card)
            or fresh and not _fresh(card)):
        raise ValueError("The Layout window or scene changed. Check the destination again")
    return card


def running_offers():
    """Include live but stale sessions, so a timed-out companion cannot redirect a send."""
    records = []
    for name in os.listdir(root()):
        if not name.endswith(".direct") or not wire.TOKEN.match(name[:-7]):
            continue
        try:
            card = _read(os.path.join(root(), name), "offer")
            if card["session"] == name[:-7] and _alive(card):
                records.append(card)
        except (KeyError, TypeError, IOError, OSError, ValueError):
            continue
    return records


def offers():
    return [offer for offer in running_offers() if _fresh(offer)]


def withdraw(session):
    name = _slot(session, "direct")
    if os.path.lexists(name):
        card = _read(name, "offer")
        if card["pid"] != os.getpid() or not _alive(card):
            raise ValueError("Only the advertising process can withdraw its Layout window")
        os.remove(name)


def _scene_capability(card):
    value = card.get("scene_import")
    return isinstance(value, int) and not isinstance(value, bool) and value == 1


def _reserve(offer, action, transformed=False):
    card = _current(offer)
    if transformed and not (_scene_capability(offer) and _scene_capability(card)):
        raise ValueError("The verified Layout companion cannot import transformed props. Update the companion")
    slot = _slot(card["session"], "direct-" + action)
    if os.path.lexists(slot):
        raise ValueError("A Layout transfer is pending. Check its result before sending again")
    ticket = wire.new_id()
    os.mkdir(os.path.join(root(), ticket), 0o700)
    return card, slot, ticket


def _record(card, action, ticket, fields):
    request = _signed("request", dict(fields, action=action, ticket=ticket,
                                      sent=time.time(), **{key: card[key] for key in IDENTITY}))
    wire.message(_file(ticket, "request.json"), request)
    return request


def _new(offer, action, fields):
    card, slot, ticket = _reserve(offer, action)
    return _record(card, action, ticket, fields), slot


def new_request(offer, model_bytes, client=None, placement=None):
    if not model_bytes or len(model_bytes) > wire.MAX_MODEL:
        raise ValueError("Model is empty or too large for Send to Layout")
    if placement is not None:
        placement = scene_source.placement_values(placement)
    card, slot, ticket = _reserve(offer, "request", transformed=placement is not None)
    model_path = _file(ticket, "model.lwo")
    fields = dict(sha=wire.digest(model_bytes), client=client or {})
    if placement is not None:
        staged_scene = scene_source.scene_bytes(model_path, placement)
        fields.update(scene_import=1, placement=placement, scene_sha=wire.digest(staged_scene))
        wire.publish(_file(ticket, "source.lws"), staged_scene)
    wire.publish(model_path, model_bytes)
    request = _record(card, "request", ticket, fields)
    wire.message(slot, request)
    return request


def _original(request):
    _verify(request, "request")
    if _read(_file(request["ticket"], "request.json"), "request") != request:
        raise ValueError("The Layout request changed")
    return request


def source_scene(request):
    """Authenticate and reconstruct the immutable canonical source scene, if any."""
    _original(request)
    if request["action"] != "request":
        raise ValueError("The Layout request is not a model addition")
    has_scene = any(key in request for key in ("scene_import", "placement", "scene_sha"))
    if not has_scene:
        return None
    if not _scene_capability(request) or "placement" not in request or "scene_sha" not in request:
        raise ValueError("Invalid transformed Layout request")
    ticket = request["ticket"]
    expected = scene_source.scene_bytes(_file(ticket, "model.lwo"), request["placement"])
    actual = wire.read(_file(ticket, "source.lws"), wire.MAX_MESSAGE)
    if wire.digest(actual) != request["scene_sha"] or actual != expected:
        raise ValueError("The staged Layout source scene changed")
    return actual


def source_scene_path(request):
    if source_scene(request) is None:
        raise ValueError("The Layout request has no transformed source scene")
    return _file(request["ticket"], "source.lws")


def _reviewed_original(original):
    """A different destination may only observe an addition that cannot still run."""
    original_ad = _slot(original["session"], "direct")
    if os.path.lexists(original_ad):
        card = _read(original_ad, "offer")
        if _identity(card) == _identity(original) and _alive(card):
            raise ValueError("The original Layout scene generation is still active")
    result = receipt(original)
    if result is not None and result.get("status") == "refused":
        raise ValueError("The original Layout addition was refused")
    if (result is None or result.get("status") != "added") and time.time() - original["sent"] <= wire.EXPIRY:
        raise ValueError("The original Layout request has not expired")
    try:
        with claim(original):
            model, shot = revision_paths(original["ticket"], "")
            if wire.digest(wire.read(model)) != original["sha"]:
                raise ValueError("The original staged Layout model changed")
            verified = wire.read(shot)
            source_scene(original)
            if result is not None and result.get("status") == "added":
                if result.get("model_sha") != original["sha"] or result.get("shot_sha") != wire.digest(verified):
                    raise ValueError("The verified Layout addition differs from its original receipt")
    except (IOError, OSError) as error:
        raise ValueError("Cannot verify the original Layout claim or evidence: %s" % error)


def _check_original(request, prove=True):
    original = _original(_read(_file(request["original"], "request.json"), "request"))
    if original["action"] != "request":
        raise ValueError("The original Layout request is not a model addition")
    if prove and abandoned(original):
        raise ValueError("The original Layout addition was explicitly abandoned")
    if _identity(original) != _identity(request):
        if request.get("reviewed") is not True:
            raise ValueError("The original Layout request is for a different scene")
        if prove:
            _reviewed_original(original)
    return original


def review_allowed(offer, original):
    """Validate a candidate for explicit reconciliation without sending a request."""
    _original(original)
    if original["action"] != "request":
        raise ValueError("The original Layout request is not a model addition")
    if abandoned(original):
        raise ValueError("The original Layout addition was explicitly abandoned")
    card = _current(offer)
    if _identity(card) != _identity(original):
        _reviewed_original(original)
    return True


def new_check(offer, original, reviewed=False):
    _original(original)
    if original["action"] != "request":
        raise ValueError("The original Layout request is not a model addition")
    if _identity(offer) != _identity(original):
        if reviewed is not True:
            raise ValueError("The original Layout scene changed. Explicitly review the destination")
        review_allowed(offer, original)
    request, slot = _new(offer, "check", dict(original=original["ticket"], reviewed=reviewed is True))
    wire.message(slot, request)
    return request


def revision_paths(original_ticket, revision):
    """Only the original staged model and its private verified revisions are adoptable."""
    if revision in ("", None):
        return _file(original_ticket, "model.lwo"), _file(original_ticket, "verified.lws")
    revision = wire.token(revision)
    return (_file(original_ticket, "model-op-" + revision + ".lwo"),
            _file(original_ticket, "verified-op-" + revision + ".lws"))


def _adopt_inputs(original, revision, target, model_sha, shot_sha):
    if (not isinstance(target, (str, type(u""))) or not _TARGET.match(target)
            or not isinstance(model_sha, (str, type(u""))) or not _SHA.match(model_sha)
            or not isinstance(shot_sha, (str, type(u""))) or not _SHA.match(shot_sha)):
        raise ValueError("Invalid private Layout revision proof")
    original = wire.token(original)
    completed = _completed().get(original)
    if completed is None:
        raise ValueError("The original Layout addition is not verified")
    _, result = completed
    if result.get("target") != target:
        raise ValueError("The Layout item differs from the original verified target")
    if revision in ("", None) and (result.get("model_sha") != model_sha
                                   or result.get("shot_sha") != shot_sha):
        raise ValueError("The original Layout model or shot differs from its verified receipt")
    model, shot = revision_paths(original, revision)
    if wire.digest(wire.read(model)) != model_sha or wire.digest(wire.read(shot)) != shot_sha:
        raise ValueError("The private Layout revision changed")


def new_adopt(offer, original_ticket, revision, target, model_sha, shot_sha):
    """Ask a reviewed window to recheck the private linked item after a restart."""
    revision = "" if revision is None else revision
    _adopt_inputs(original_ticket, revision, target, model_sha, shot_sha)
    request, slot = _new(offer, "adopt", dict(original=original_ticket, revision=revision,
                                             target=target, model_sha=model_sha, shot_sha=shot_sha))
    wire.message(slot, request)
    return request


def _process_dead(original):
    """Require a dead process or proven PID reuse, not a stale heartbeat."""
    stamp = process_start(original["pid"])
    if stamp is not None:
        return stamp != original["start"]
    if os.name == "nt":
        return False  # Windows live transfers remain disabled.
    try:
        os.kill(original["pid"], 0)
    except OSError as error:
        return error.errno == errno.ESRCH
    return False


def _abandon_destination(offer, original):
    card = _current(offer)
    if (card["session"] == original["session"] or card["scene"] != "Untitled"
            or type(card.get("abandon_empty")) is not int or card["abandon_empty"] != 1
            or type(offer.get("abandon_empty")) is not int or offer["abandon_empty"] != 1):
        raise ValueError("Choose a fresh Untitled Layout with the matching companion")
    return card


def _abandon_original(original):
    """Validate immutable recovery and the original still-pending slot under its claim."""
    _original(original)
    if original["action"] != "request" or (receipt(original) or {}).get("status") != "recovery":
        raise ValueError("Only a signed failed Layout addition can be abandoned")
    if not _process_dead(original):
        raise ValueError("The original Layout process is still running or cannot be identified")
    if original["ticket"] in _completed():
        raise ValueError("The original Layout addition was already verified")
    if _read(_slot(original["session"], "direct-request"), "request") != original:
        raise ValueError("The original Layout request is no longer pending")
    if abandoned(original):
        raise ValueError("The original Layout addition was already abandoned")


def abandon_allowed(offer, original):
    """Preview a possible read-only blank-scene proof for a dead failed send."""
    _abandon_destination(offer, original)
    with claim(original):
        _abandon_original(original)
    return True


def new_abandon(offer, original, acknowledged=False):
    if acknowledged is not True:
        raise ValueError("Explicitly acknowledge abandoning the failed Layout addition")
    abandon_allowed(offer, original)
    request, slot = _new(offer, "abandon", dict(original=original["ticket"],
                                                original_mac=original["mac"], acknowledged=True))
    wire.message(slot, request)
    return request


def _abandon_request(request):
    original = _original(_read(_file(request["original"], "request.json"), "request"))
    if (request["action"] != "abandon" or request.get("acknowledged") is not True
            or request.get("original_mac") != original["mac"] or original["action"] != "request"):
        raise ValueError("Invalid acknowledged Layout abandonment request")
    return original


def authorize(request, offer):
    """Check immediately before mutation, and again before accepting readback."""
    _original(request)
    card = _current(offer)
    wire.check_deadline(request)
    if _identity(request) != _identity(card):
        raise ValueError("This request was addressed to another Layout scene")
    if os.path.lexists(_file(request["ticket"], "cancel.json")):
        raise ValueError("The Layout transfer was cancelled")
    if _read(_slot(card["session"], "direct-" + request["action"]), "request") != request:
        raise ValueError("The Layout request is no longer pending")
    if request["action"] == "request" and _scene_capability(request) and not _scene_capability(card):
        raise ValueError("The Layout companion can no longer import transformed props")
    if request["action"] == "check":
        _check_original(request)
    elif request["action"] == "adopt":
        _adopt_inputs(request["original"], request["revision"], request["target"],
                      request["model_sha"], request["shot_sha"])
    elif request["action"] == "abandon":
        abandon_allowed(card, _abandon_request(request))


def _receive(offer, action):
    name = _slot(offer["session"], "direct-" + action)
    if not os.path.lexists(name):
        return None
    request = _read(name, "request")
    if request["action"] != action:
        raise ValueError("Unexpected Layout request type")
    claimed = _file(request["ticket"], "claimed.json")
    if os.path.lexists(claimed):
        return None
    authorize(request, offer)
    wire.message(claimed, _signed("claim", dict(ticket=request["ticket"])))
    return request


def receive(offer):
    request = _receive(offer, "request")
    if request is None:
        return None
    label = "model"
    try:
        data = wire.read(_file(request["ticket"], "model.lwo"))
        if wire.digest(data) != request["sha"]:
            raise ValueError("The staged Layout model changed")
        label = "scene"
        source_scene(request)
    except (IOError, OSError, ValueError) as error:
        # The authenticated claim was made before reading the staged mesh.
        # This is a proven refusal, and no companion mutation can follow.
        with claim(request):
            reply(request, "refused", reason="Staged Layout %s rejected: %s" % (label, error))
        return None
    return request, data


def receive_check(offer):
    request = _receive(offer, "check")
    if request is None:
        return None
    return request, _check_original(request, prove=False)


def _pending_recheck(offer, action):
    card = _current(offer)
    slot = _slot(card["session"], "direct-" + action)
    if not os.path.lexists(slot):
        return None
    request = _original(_read(slot, "request"))
    if request["action"] != action or request["session"] != card["session"]:
        raise ValueError("Unexpected pending Layout recheck")
    return request


def pending_check(offer):
    """Find an earlier read-only verification for this session, even after expiry."""
    request = _pending_recheck(offer, "check")
    if request is not None:
        _check_original(request, prove=False)
    return request


def pending_adopt(offer):
    """Find an earlier read-only recheck for this session, even after expiry."""
    return _pending_recheck(offer, "adopt")


def receive_adopt(offer):
    """Claim one authenticated explicit recheck; no model or path is received."""
    return _receive(offer, "adopt")


def pending_abandon(offer):
    request = _pending_recheck(offer, "abandon")
    if request is not None:
        _abandon_request(request)
    return request


def receive_abandon(offer):
    request = _receive(offer, "abandon")
    if request is None:
        return None
    return request, _abandon_request(request)


@contextmanager
def claim(request):
    """Hold the unique claim lock during the entire companion transaction."""
    name = _file(request["ticket"], "claimed.json")
    if _read(name, "claim")["ticket"] != request["ticket"]:
        raise ValueError("The Layout request claim changed")
    with open(name, "r+b") as stream:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def reply(request, status, **fields):
    _original(request)
    result = _signed("receipt", dict(fields, status=status, request_mac=request["mac"],
                                     ticket=request["ticket"]))
    wire.message(_file(request["ticket"], "receipt.json"), result)
    return result


def receipt(request):
    _original(request)
    name = _file(request["ticket"], "receipt.json")
    if not os.path.lexists(name):
        return None
    result = _read(name, "receipt")
    if result["ticket"] != request["ticket"] or result["request_mac"] != request["mac"]:
        raise ValueError("Layout returned a receipt for a different request")
    return result


def pending_requests():
    requests = []
    for name in os.listdir(root()):
        if name.endswith(".direct-request") and wire.TOKEN.match(name[:-15]):
            record = _read(os.path.join(root(), name), "request")
            if record["session"] != name[:-15] or record["action"] != "request":
                raise ValueError("Unexpected pending Layout request")
            requests.append(_original(record))
    return requests


def _completed():
    completed = {}
    for name in os.listdir(root()):
        if not wire.TOKEN.match(name) or not os.path.isdir(os.path.join(root(), name)):
            continue
        record_path = _file(name, "request.json")
        if not os.path.lexists(record_path):
            continue  # The client may have exited before creating a request.
        record = _read(record_path, "request")
        if record["ticket"] != name:
            raise ValueError("The Layout transfer journal changed")
        result = receipt(record)
        if result is None:
            continue
        original = None
        if record["action"] == "request" and result["status"] in ("added", "confirmed", "updated"):
            original = record
        elif record["action"] == "check" and result["status"] == "confirmed":
            original = _check_original(record, prove=False)
        if original is not None:
            ticket = original["ticket"]
            if ticket in completed:
                previous = completed[ticket][1]
                if any(previous.get(key) != result.get(key) for key in ("target", "model_sha", "shot_sha")):
                    raise ValueError("Layout addition receipts disagree on the verified revision")
            completed[ticket] = (original, result)
    return completed


def completed_requests():
    """The immutable history survives releasing a slot and native Undo."""
    return [record for record, result in _completed().values()]


def _empty_proof(original, check):
    _original(check)
    if _abandon_request(check) != original:
        raise ValueError("The blank Layout proof belongs to another failed send")
    result = receipt(check)
    if not result or result.get("status") != "empty" or result.get("empty") is not True:
        raise ValueError("Layout has not verified the fresh empty scene")
    if _read(_file(check["ticket"], "claimed.json"), "claim")["ticket"] != check["ticket"]:
        raise ValueError("The blank Layout proof has no authenticated claim")
    return result


def abandoned(original):
    """Read and authenticate the terminal abandonment journal, never remove evidence."""
    _original(original)
    name = _file(original["ticket"], "abandoned.json")
    if not os.path.lexists(name):
        return None
    marker = _read(name, "abandoned")
    if marker.get("original") != original["ticket"] or marker.get("original_mac") != original["mac"]:
        raise ValueError("The abandoned Layout journal changed")
    check = _read(_file(marker["proof"], "request.json"), "request")
    result = _empty_proof(original, check)
    if marker.get("proof_mac") != result["mac"]:
        raise ValueError("The abandoned Layout proof changed")
    return marker


def _no_live_check(original):
    """An earlier live confirmation must not race abandonment of the same prop."""
    for name in os.listdir(root()):
        if not wire.TOKEN.match(name) or not os.path.isdir(os.path.join(root(), name)):
            continue
        record = _file(name, "request.json")
        if not os.path.lexists(record):
            continue
        check = _read(record, "request")
        if check["ticket"] != name:
            raise ValueError("The Layout verification journal changed")
        if check["action"] != "check" or check.get("original") != original["ticket"]:
            continue
        claimed = _file(check["ticket"], "claimed.json")
        if os.path.lexists(claimed):
            with claim(check):
                pass
        slot = _slot(check["session"], "direct-check")
        if (not os.path.lexists(slot) or _read(slot, "request") != check
                or receipt(check) is not None):
            continue
        try:
            wire.check_deadline(check)
        except ValueError:
            continue
        if _alive(check):
            raise ValueError("An earlier Layout confirmation is still pending")


def complete_abandon(original, check=None):
    """Record the explicit abandonment before releasing only its original pending slot."""
    marker = abandoned(original)
    if marker is not None:
        if check is not None:
            _original(check)
            if check["ticket"] != marker["proof"]:
                raise ValueError("A different Layout proof already abandoned this send")
        if original["ticket"] in _completed():
            raise ValueError("The abandoned Layout addition was also verified")
        finish(original)
        return marker
    if check is None:
        raise ValueError("Layout must verify the fresh empty scene")
    result = _empty_proof(original, check)
    card = _read(_slot(check["session"], "direct"), "offer")
    authorize(check, card)
    with claim(original):
        _abandon_original(original)
        _no_live_check(original)
        if original["ticket"] in _completed():
            raise ValueError("The original Layout addition was already verified")
        _abandon_destination(card, original)
        wire.check_deadline(check)
        marker = _signed("abandoned", dict(original=original["ticket"], original_mac=original["mac"],
                                            proof=check["ticket"], proof_mac=result["mac"]))
        wire.message(_file(original["ticket"], "abandoned.json"), marker)
        finish(original)
    return marker


def cancel(request):
    """True proves no command was authorized. A claimed send needs reconciliation."""
    _original(request)
    name = _file(request["ticket"], "cancel.json")
    if not os.path.lexists(name):
        wire.message(name, _signed("cancel", dict(ticket=request["ticket"])))
    return not os.path.lexists(_file(request["ticket"], "claimed.json"))


def finish(request):
    """Release the authenticated slot after explicit confirmation or cancellation."""
    _original(request)
    slot = _slot(request["session"], "direct-" + request["action"])
    if os.path.lexists(slot):
        if _read(slot, "request") != request:
            raise ValueError("A different Layout transfer is pending")
        os.remove(slot)
