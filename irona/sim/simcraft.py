"""Finds SimCraft, runs a private headless server for one command, and prepares the board copy it reads."""

import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, Tuple

from irona.contract import MissingInput, _simcraft_exe

_PORT = os.environ.get("SIMCRAFT_PORT", "")
GUI_PORT = int(_PORT) if _PORT.isdigit() else 47800  # the user's window: never driven by Irona


def find_binary():
    env = os.environ.get("SIMCRAFT_BIN")
    return env if env and Path(env).is_file() else _simcraft_exe()


def _module():
    try:
        return importlib.import_module("pysimcraft")
    except ImportError:
        pass
    folder = Path(os.environ.get("SIMCRAFT_PYTHON") or Path.home() / "simcraft" / "python")
    if (folder / "pysimcraft" / "__init__.py").is_file():
        sys.path.append(str(folder))
        return importlib.import_module("pysimcraft")
    raise MissingInput(f"pysimcraft was not found: install it, or set SIMCRAFT_PYTHON to SimCraft's python folder "
                       f"(looked in {folder})")


def available() -> bool:
    try:
        _module()
    except MissingInput:
        return False
    return find_binary() is not None


def _free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port != GUI_PORT:
            return port


@contextmanager
def session():
    """A SimCraft client on its own server, stopped on exit."""
    binary = find_binary()
    if not binary:
        raise MissingInput("SimCraft was not found: install it, put `simcraft` on PATH or set SIMCRAFT_BIN")
    module = _module()
    try:
        client = module.connect(port=_free_port(), binary=binary)
    except (module.SimCraftError, OSError) as e:
        raise MissingInput(f"SimCraft did not start: {e} (start SimCraft once so that it creates its token)")
    with client:
        yield client


NO_KICAD = "KiCad's Python was not found"


def refill(pcb: Path, work: Path) -> Tuple[Path, Optional[str]]:
    """(a copy of the board in `work` with its zones filled, None), or (the plain copy, why it was not filled)."""
    from irona.layout.commands import _kicad_python

    copy = work / pcb.name
    shutil.copy2(pcb, copy)
    for extra in pcb.parent.glob("*.kicad_[pd]r[ou]"):
        shutil.copy2(extra, work / extra.name)
    try:
        python = _kicad_python([work])
    except MissingInput:
        return copy, NO_KICAD
    script = work / "kicad_script.py"
    shutil.copy2(Path(__file__).parents[1] / "route" / "kicad_script.py", script)
    out = work / "filled" / pcb.name
    out.parent.mkdir(exist_ok=True)
    (work / "spec.json").write_text(json.dumps({"board": str(copy), "out": str(out)}), encoding="utf-8")
    r = subprocess.run(python + [str(script), str(work / "spec.json")], capture_output=True, text=True, timeout=900)
    if r.returncode == 0 and out.exists():
        return out, None
    errors = [line for line in (r.stderr + r.stdout).splitlines() if line.strip() and "Gtk" not in line]
    return copy, f"KiCad exit {r.returncode}: {' '.join(errors)[-300:]}"
