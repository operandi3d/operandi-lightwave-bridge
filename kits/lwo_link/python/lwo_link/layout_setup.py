"""One-time registration of the companion installed alongside this kit."""
from pathlib import Path
import re
import subprocess
import sys

from .lwo3 import LinkError

LAYOUT = Path(__file__).resolve().parents[2] / "layout"
PLUGIN = "OperandiOpen.py"
FILES = (PLUGIN, "operandi_apply.py", "operandi_inbox.py", "operandi_live_mesh.py",
         "operandi_pulse.py", "operandi_shot_check.py", "operandi_wire.py")
SAVED = "Open updates require Layout 2025.0.5 on Mac. Use Transfer Changes → Send to New Revision."


def registration():
    """A single native Layout command with no scene, selection or user field as input."""
    if LAYOUT.is_symlink() or any((LAYOUT / name).is_symlink() or not (LAYOUT / name).is_file()
                                  for name in FILES):
        raise LinkError("The Layout plug-in files are missing or redirected. Reinstall LWO Link.")
    path = str(LAYOUT / PLUGIN)
    # Layout takes the remaining text as a raw path, including spaces.
    # For punctuation or control characters, use its file picker instead.
    if not re.fullmatch(r"/[A-Za-z0-9_./() -]+", path):
        raise LinkError("Use Add Plug-ins in Layout to select OperandiOpen.py here\n" + str(LAYOUT))
    return "AddPlugins " + path


def copy_setup():
    if sys.platform != "darwin":
        raise LinkError(SAVED)
    command = registration()
    try:
        subprocess.run(["/usr/bin/pbcopy"], input=command.encode("ascii"), check=True, timeout=3)
    except (OSError, subprocess.SubprocessError) as error:
        raise LinkError("Could not copy setup. In Layout use Add Plug-ins to choose\n"
                        + str(LAYOUT / PLUGIN)) from error
    return ("Copied the plug-in command. In Layout, paste it into Utilities → Command Input "
            "and press Return.\nSelect the prop and run Operandi Connect. "
            "Then click Check Connection here.")
