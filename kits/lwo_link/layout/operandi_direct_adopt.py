"""Read back a previously sent prop in an explicitly chosen Layout scene."""
from __future__ import absolute_import

import operandi_apply as apply
import operandi_direct_wire as direct_wire
import operandi_wire as wire


def check(listener, request):
    """Authorize again after live readback, then arm the exact accepted prop."""
    with direct_wire.claim(request):
        try:
            listener._authorize(request)
            model, shot = direct_wire.revision_paths(request["original"], request["revision"])
            model_sha, shot_sha = wire.digest(wire.read(model)), wire.digest(wire.read(shot))
            if (model_sha != request["model_sha"] or shot_sha != request["shot_sha"]):
                raise ValueError("The accepted private model or scene changed")
            update = apply.Update(listener.lw, shot, model, request["target"], wire.new_id(),
                                  listener.valid, private=True)
            update.verify_current()
            listener._authorize(request)
            listener.on_added(shot, model, request["target"])
        except Exception as error:
            direct_wire.reply(request, "refused", reason=str(error))
            return
        direct_wire.reply(request, "adopted", target=request["target"],
                          model_sha=model_sha, shot_sha=shot_sha)
