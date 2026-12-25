"""Runs KiBot for the outputs kicad-cli does not make: interactive BOM, 3D renders and a STEP model (kibot.yaml).

A `kibot` on PATH is used (as in CI); otherwise Docker or Podman with the pinned image. The image is never pulled
here: it is several GB, so that is the user's choice."""

import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from irona.contract import scratch_dir
from irona.project import Project

IMAGE = "ghcr.io/inti-cmnb/kicad10_auto_full@sha256:96e75f885b15617c6b38aef11db7856a93f4367cab7a0b6c2b30465557619330"
CONFIG = Path(__file__).with_name("kibot.yaml")
TIMEOUT_S = 900
MARKER = ".irona-kibot"        # in a folder of outputs Irona made, so it never removes anyone else's
OUTPUT = "irona-kibot-out"     # KiBot writes here, in the copy: not a name a project uses


@dataclass
class Result:
    files: List[Path] = field(default_factory=list)
    skipped: Optional[str] = None
    failed: Optional[str] = None
    warnings: List[str] = field(default_factory=list)


def _runner(work: Path, inside: str = ".", name: str = "irona-kibot") -> Optional[List[str]]:
    """The command prefix that runs KiBot in `work`/`inside`, or None."""
    local = shutil.which("kibot")
    if local:
        return [local]
    for engine in ("docker", "podman"):
        exe = shutil.which(engine)
        if not exe:
            continue
        try:
            found = subprocess.run([exe, "image", "inspect", IMAGE], capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            found = False
        if found:
            user = ["--userns=keep-id"] if engine == "podman" else []
            # Under rootless Docker the container's root is already this user; any other id cannot write the folder.
            ids = ["-u", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") and not _rootless(exe, engine) else []
            return [exe, "run", "--rm", "--name", name, "--pull=never", "--network=none", *user, *ids, "-e", "HOME=/tmp",
                    "-v", f"{work}:/work:Z", "-w", f"/work/{inside}", IMAGE, "kibot"]
    return None


def _rootless(exe: str, engine: str) -> bool:
    if engine != "docker":
        return False
    try:
        r = subprocess.run([exe, "info", "-f", "{{.SecurityOptions}}"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return b"rootless" in (r.stdout or b"")


def _stopped() -> Optional[str]:
    """A container engine that is installed but does not answer, when none does."""
    down = []
    for engine in ("docker", "podman"):
        exe = shutil.which(engine)
        if not exe:
            continue
        try:
            if subprocess.run([exe, "info"], capture_output=True, timeout=60).returncode == 0:
                return None
        except (OSError, subprocess.TimeoutExpired):
            pass
        down.append(engine)
    return down[0] if down else None


def available() -> bool:
    return _runner(Path(".")) is not None


def _outside_files(project: Path) -> List[str]:
    """Sheets and 3D models that the project refers to outside its folder, as paths relative to it."""
    found, todo, seen = set(), list(project.glob("*.kicad_sch")) + list(project.glob("*.kicad_pcb")), set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        refs = [(path.parent, m) for m in re.findall(r'\(property\s+"Sheet ?file"\s+"([^"]+)"', text)]
        refs += [(project, m) for m in re.findall(r'\(model\s+"([^"]+)"', text)]
        for base, ref in refs:
            ref = ref.replace("${KIPRJMOD}", str(project))
            if "${" in ref or (os.path.isabs(ref) and not ref.startswith(str(project))):
                continue  # a library variable or a fixed location: KiBot reports what it cannot find
            target = Path(os.path.normpath(base / ref))
            if not target.is_file():
                continue
            if target.suffix == ".kicad_sch":
                todo.append(target)
            relative = os.path.relpath(target, project)
            if relative.startswith(".."):
                found.add(relative)
    return sorted(found)


def _ignore(folder: str, names: List[str]) -> List[str]:
    skip = set(shutil.ignore_patterns("irona-out", ".git", "*-backups", OUTPUT)(folder, names))
    for name in names:  # broken links, pipes and sockets cannot be copied
        path = os.path.join(folder, name)
        if not (os.path.isfile(path) or os.path.isdir(path)):
            skip.add(name)
    return list(skip)


def _copy_project(project: Path, work: Path) -> str:
    """Copies the project into `work`, keeping the places of files outside it; returns its folder under `work`."""
    outside = _outside_files(project)
    depth = max((Path(r).parts.count("..") for r in outside), default=0)
    inside = "/".join(["up"] * depth + ["project"])
    copy = work / inside
    shutil.copytree(project, copy, ignore=_ignore)
    for folder, _, _ in os.walk(work):  # a read-only project must not give a read-only copy
        os.chmod(folder, os.stat(folder).st_mode | 0o700)
    for relative in outside:
        target = Path(os.path.normpath(copy / relative))
        if work in target.parents:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(project / relative, target)
    return inside


def _clear(dest: Path) -> Optional[str]:
    """Removes the outputs of an earlier run; anything Irona did not make stays, and the reason is returned."""
    if not dest.exists() and not dest.is_symlink():
        return None
    ours = dest.is_dir() and not dest.is_symlink() and ((dest / MARKER).exists() or not any(dest.iterdir()))
    if not ours:
        return f"{dest} exists and was not made by Irona: move it, or use another --out"
    shutil.rmtree(dest)
    return None


def run(project_dir: Path, out_dir: Path) -> Result:
    """Writes KiBot's outputs to `out_dir`/kibot; what an earlier run wrote there is removed first."""
    pr = Project(project_dir)
    dest = Path(out_dir) / "kibot"
    try:
        theirs = _clear(dest)
        if theirs:
            return Result(failed=theirs)
        if not pr.pcb:
            return Result(skipped="no .kicad_pcb in the project")
        return _run(pr, dest)
    except (OSError, shutil.Error) as e:
        return Result(failed=f"{type(e).__name__}: {str(e)[-500:]}")


def _run(pr: Project, dest: Path) -> Result:
    work = scratch_dir("irona-kibot-")
    name = work.name
    try:
        if not _runner(work):
            if Path("/.flatpak-info").exists():  # inside KiCad: a download would not help
                return Result(skipped="KiBot cannot run inside KiCad's sandbox: run `irona docs` in a terminal")
            engine = _stopped()
            if engine:
                return Result(skipped=f"{engine} is installed but not running (or you may not use it): start it, "
                                      "then run `irona docs` again")
            return Result(skipped=f"KiBot was not found; to get it run `docker pull {IMAGE}` (about 5 GB)")
        inside = _copy_project(Path(pr.dir).resolve(), work)
        command = _runner(work, inside, name)
        copy = work / inside
        shutil.copy2(CONFIG, copy / "irona-kibot.yaml")
        args = ["-c", "irona-kibot.yaml", "-b", Path(pr.pcb).name, "-d", OUTPUT]
        if pr.sch:
            args += ["-e", Path(pr.sch).name]
        finished = False
        try:
            r = subprocess.run(command + args, cwd=copy, capture_output=True, text=True, timeout=TIMEOUT_S)
            finished = True
        except subprocess.TimeoutExpired:
            return Result(failed=f"KiBot did not finish within {TIMEOUT_S} s")
        finally:
            if not finished and "--name" in command:  # stopping the client leaves the container running
                subprocess.run([command[0], "rm", "-f", name], capture_output=True, timeout=60)
        lines = [ln for ln in (r.stdout + "\n" + r.stderr).splitlines() if ln.strip()]
        if r.returncode != 0:
            errors = [ln for ln in lines if "ERROR" in ln] or lines
            return Result(failed=f"exit {r.returncode}: {' | '.join(errors[-3:])[-600:]}")
        if not (copy / OUTPUT).is_dir():
            return Result(failed="KiBot wrote no outputs")
        shutil.copytree(copy / OUTPUT, dest)
        (dest / MARKER).write_text("made by `irona docs`\n", encoding="utf-8")
        return Result(files=sorted(p for p in dest.rglob("*") if p.is_file() and p.name != MARKER),
                      warnings=[ln.strip() for ln in lines if "WARNING" in ln and "3d model" in ln.lower()][:10])
    finally:
        shutil.rmtree(work, ignore_errors=True)
