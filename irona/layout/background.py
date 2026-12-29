"""`irona search` run beside KiCad: it takes minutes to an hour, so the plugin starts it as its own program and looks
in on it. One search per project; its output goes to irona-out. No KiCad imports."""

import json
import os
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
_started: Dict[int, subprocess.Popen] = {}


@dataclass
class Status:
    state: str = "none"                  # none, running, done, failed or stopped
    progress: str = ""
    findings: List[Dict[str, Any]] = field(default_factory=list)
    layouts: List[Dict[str, Any]] = field(default_factory=list)
    folder: Path = None


def _paths(project: Path):
    out = Path(project).resolve() / "irona-out"
    return out, out / "layout-search.log", out / "layout-search.json", out / "layout-search.pid"


def _alive(pid: int) -> bool:
    if pid in _started:
        return _started[pid].poll() is None
    try:  # started by an earlier window or session: the number may since belong to something else
        return b"search" in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False


def start(project: Path, candidates: int, shrink: bool) -> None:
    project = Path(project).resolve()
    out, log, result, pid = _paths(project)
    if status(project).state == "running":
        raise RuntimeError("a search of this project is already running")
    out.mkdir(exist_ok=True)
    result.unlink(missing_ok=True)
    command = [shutil.which("python3") or sys.executable, "-m", "irona", "search", str(project),
               "--candidates", str(candidates), "--out", str(result)] + (["--shrink"] if shrink else [])
    paths = [str(ROOT)] + [p for p in [os.environ.get("PYTHONPATH")] if p]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(paths)}
    with log.open("w", encoding="utf-8") as f:
        process = subprocess.Popen(command, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT, env=env,
                                   start_new_session=True)  # so that `stop` reaches the routers it starts
    _started[process.pid] = process
    pid.write_text(str(process.pid), encoding="utf-8")


def stop(project: Path) -> None:
    pid = _paths(project)[3]
    if status(project).state != "running":
        return
    number = int(pid.read_text(encoding="utf-8"))
    os.killpg(number, signal.SIGTERM)
    if number in _started:
        _started[number].wait(timeout=10)
    pid.write_text("stopped", encoding="utf-8")


def status(project: Path) -> Status:
    out, log, result, pid = _paths(project)
    if not pid.exists():
        return Status()
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    lines = text.splitlines()
    progress = next((ln[len("PROGRESS "):] for ln in reversed(lines) if ln.startswith("PROGRESS ")), "starting")
    number = pid.read_text(encoding="utf-8").strip()
    folder = out / "layout-search"
    if number == "stopped":
        return Status("stopped", progress, folder=folder)
    if number.isdigit() and _alive(int(number)):
        return Status("running", progress, folder=folder)
    if not result.exists():
        last = [ln for ln in lines if ln.strip() and not ln.startswith("PROGRESS ")]
        return Status("failed", last[-1] if last else "the search ended without saying why", folder=folder)
    done = json.loads(result.read_text(encoding="utf-8"))
    ranked = folder / "results.json"
    layouts = json.loads(ranked.read_text(encoding="utf-8"))["layouts"] if done.get("data") and ranked.exists() else []
    return Status("done", progress, done.get("findings", []), layouts, folder)
