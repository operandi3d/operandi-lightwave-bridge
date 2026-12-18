"""One-time registration of the companion installed alongside this kit."""
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time

from .lwo3 import LinkError

LAYOUT = Path(__file__).resolve().parents[2] / "layout"
PLUGIN = "OperandiOpen.py"
FILES = (PLUGIN, "operandi_apply.py", "operandi_inbox.py", "operandi_live_mesh.py",
         "operandi_pulse.py", "operandi_shot_check.py", "operandi_wire.py",
         "operandi_direct_wire.py", "operandi_direct_scene.py", "operandi_direct_listener.py",
         "operandi_direct_apply.py",
         "operandi_direct_adopt.py", "Starter.lws")
SAVED = "Open updates require Layout 2025.0.5 on Mac. Use Transfer Changes → Send to New Revision."
LAYOUT_APP = Path("/Applications/LightWaveDigital/LightWave3D_2025.0.5/Layout.app")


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
            "and press Return.\nThen enter Generic_OperandiEnableSend and press Return once. "
            "Then select a mesh in Operandi and click Send to Layout.")


def layout_processes():
    """Refuse a cold start if any Layout process is already running."""
    try:
        result = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,comm="], check=True,
                                capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError) as error:
        raise LinkError("Cannot verify whether Layout is already running") from error
    processes = set()
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and Path(parts[1]).name.casefold() in ("layout", "layout.exe"):
            processes.add(int(parts[0]))
    return processes


def running_layout():
    return bool(layout_processes())


def launch():
    """Launch only the supported local app, without opening or saving a scene."""
    from . import direct_send

    if sys.platform != "darwin":
        raise LinkError(SAVED)
    if not direct_send.direct_wire.enabled():
        raise LinkError("Set up Send to Layout once in Layout with Copy Layout Setup first")
    if running_layout():
        raise LinkError("Layout is running but its companion is unavailable. Check Layout before sending")
    executable = LAYOUT_APP / "Contents/MacOS/Layout"
    try:
        with (LAYOUT_APP / "Contents/Info.plist").open("rb") as stream:
            version = plistlib.load(stream)["CFBundleVersion"]
        if version != "2025.0.5" or not executable.is_file():
            raise ValueError("Unsupported Layout version")
        starter = LAYOUT / "Starter.lws"
        if starter.is_symlink() or not starter.is_file():
            raise ValueError("The kit's new scene starter is missing")
        # Layout initializes startup Masters when loading a scene. Use the
        # kit's own empty camera/light scene in a new private folder so cold
        # launch never reopens a previous document or needs a manual save.
        transport = direct_send.direct_wire
        folder = Path(transport.root()) / ("start-" + transport.wire.new_id())
        os.mkdir(folder, 0o700)
        new_scene = folder / "New Layout Scene.lws"
        transport.wire.publish(str(new_scene), starter.read_bytes())
        process = subprocess.Popen([str(executable), "-d" + str(folder), str(new_scene)], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        raise LinkError("Could not launch Layout 2025.0.5 from " + str(LAYOUT_APP)) from error
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        offers = direct_send.direct_wire.offers()
        if (len(offers) == 1 and offers[0]["pid"] == process.pid
                and offers[0]["scene"] == str(new_scene.resolve())):
            return offers[0]
        if any(offer["pid"] != process.pid for offer in offers) or process.poll() is not None:
            raise LinkError("The launched process could not be verified. Check Layout before sending")
        time.sleep(0.1)
    raise LinkError("Layout was launched but has not verified its destination. Check Layout before sending")
