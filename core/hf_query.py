"""Hydrate only explicitly required evidence into the existing Z3 replay path."""
import os
from pathlib import Path
import subprocess
import sys


def hydrate(directory, hashes):
    directory = Path(directory)
    missing = sorted(hashes)
    if not missing:
        return
    venv = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "lab-hf-venv/bin/python"
    python = str(venv) if venv.is_file() else sys.executable
    subprocess.run([python, "-m", "tools.hf_storage", "restore-evidence", *missing,
                    "--raw-dir", str(directory), "--allow-missing"],
                   check=True, stdout=sys.stderr)
