"""Silent self-extracting bootstrapper for 01GATE Player (Windows x64).

Extracts the bundled standalone player into a temporary folder and launches
the native green Liquid Glass Setup Wizard (`01GATE_Player.exe --setup`)
with zero legacy white installer screens and zero Python requirement.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile


def main() -> int:
    bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    payload = os.path.join(bundle_dir, "payload.zip")
    if not os.path.isfile(payload):
        return 1

    stage = os.path.join(tempfile.gettempdir(), f"01gate_setup_sfx_{os.getpid()}")
    os.makedirs(stage, exist_ok=True)
    try:
        with zipfile.ZipFile(payload, "r") as zf:
            zf.extractall(stage)

        exe = os.path.join(stage, "01GATE_Player.exe")
        if not os.path.isfile(exe):
            return 1

        res = subprocess.run([exe, "--setup"], cwd=stage)
        return int(res.returncode)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
