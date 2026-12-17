"""Run generated kit fixtures in an isolated Python-enabled editor."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

HOST = os.environ.get("OPERANDI_MCP")
KIT = Path(__file__).resolve().parents[1] / "kits" / "lwo_link" / "python"


def run_recipe(case, *steps):
    """Supply Python source and optional native scene_save / scene_load steps."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        setup = """
import sys, json
from pathlib import Path
import operandi as op
sys.dont_write_bytecode = True
sys.path.insert(0, %r)
from lwo_link import object_link as link
root = Path(%r)
""" % (str(KIT), str(root))
        requests = []
        for step in steps:
            if step in ("scene_load", "scene_save"):
                args = {"path": str(root / "Result.opscene")}
                requests.append({"tool": step, "arguments": args})
            else:
                requests.append({"tool": "python_run", "arguments": {"code": setup + step}})
        recipe = root / "test.json"
        recipe.write_text(json.dumps(requests))
        result = subprocess.run([HOST, "--recipe", str(recipe)], capture_output=True,
                                env=dict(os.environ, OPERANDI_DEV_DATA=folder), text=True)
        case.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        case.assertEqual(len(rows), len(steps))
        case.assertTrue(all(row["ok"] for row in rows), result.stdout)
