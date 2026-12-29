"""Where the pinned routers live (IRONA_HOME, default ~/.local/share/irona) and how they get there."""

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path
from typing import List

from irona.contract import MissingInput


def versions() -> dict:
    return tomllib.loads(Path(__file__).with_name("versions.toml").read_text(encoding="utf-8"))


def home() -> Path:
    return Path(os.environ.get("IRONA_HOME") or Path.home() / ".local" / "share" / "irona")


def env() -> dict:
    """The environment for the routers' Python: without the caller's own PYTHONPATH and PYTHONHOME, which KiCad
    sets for its bundled Python and which would load packages built for another version."""
    return {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}


def _need(path: Path, what: str, flag: str = "") -> Path:
    if not path.exists():
        raise MissingInput(f"{what} is not installed: run `irona route install{flag}`")
    return path


def python() -> str:
    return str(_need(home() / "venv" / "bin" / "python", "The routers' Python environment"))


def _krt_dir() -> Path:
    return home() / "krt" / versions()["krt"]["version"] / "plugins"


def krt_script() -> Path:
    return _need(_krt_dir() / "py_router" / "route.py", "KiCadRoutingTools")


def freerouting_jar() -> Path:
    return _need(home() / "freerouting" / versions()["freerouting"]["url"].rsplit("/", 1)[1], "Freerouting")


def java() -> str:
    """The runtime `irona route install` put beside the routers, else the system's."""
    own = sorted((home() / "venv").glob("lib/python*/site-packages/jdk4py/java-runtime/bin/java"))
    found = str(own[-1]) if own else shutil.which("java")
    if not found:
        raise MissingInput("java not found: run `irona route install`")
    return found


def missing() -> List[str]:
    """What routing a whole board still needs, in words; empty when it is all there."""
    out = []
    for need in (python, krt_script, freerouting_jar, java):
        try:
            need()
        except MissingInput as e:
            out.append(str(e))
    return out


def orthoroute_main() -> Path:
    name = f"OrthoRoute-{versions()['orthoroute']['version']}"
    return _need(home() / "orthoroute" / name / "main.py", "OrthoRoute", " --orthoroute")


def download(url: str, sha256: str, dest: Path) -> Path:
    """Fetches url to dest unless dest already has the right digest; a wrong download is not kept."""
    if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == sha256:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=600) as r, part.open("wb") as f:
            shutil.copyfileobj(r, f)
        got = hashlib.sha256(part.read_bytes()).hexdigest()
        if got != sha256:
            raise MissingInput(f"{url}: SHA-256 is {got}, expected {sha256}; nothing installed")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


def _pip(packages: List[str]) -> None:
    venv = home() / "venv"
    if not (venv / "bin" / "python").exists():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, capture_output=True)
    exe = str(venv / "bin" / "python")
    if shutil.which("uv"):
        cmd = ["uv", "pip", "install", "-q", "--python", exe]
    else:
        if subprocess.run([exe, "-c", "import pip"], capture_output=True, env=env()).returncode != 0:
            subprocess.run([exe, "-m", "ensurepip"], capture_output=True, env=env())  # uv venvs come without pip
        cmd = [exe, "-m", "pip", "install", "-q"]
    r = subprocess.run(cmd + packages, capture_output=True, text=True, env=env())
    if r.returncode != 0:
        raise MissingInput(f"could not install {', '.join(packages)}: {r.stderr.strip()[-400:]}")


def install(orthoroute: bool = False) -> List[str]:
    """Downloads and unpacks what is missing; returns what is installed."""
    pins, done = versions(), []
    jar = pins["freerouting"]
    download(jar["url"], jar["sha256"], home() / "freerouting" / jar["url"].rsplit("/", 1)[1])
    done.append("freerouting")

    krt = pins["krt"]
    archive = download(krt["url"], krt["sha256"], home() / "krt" / krt["url"].rsplit("/", 1)[1])
    if not (_krt_dir() / "py_router" / "route.py").exists():
        with zipfile.ZipFile(archive) as z:
            z.extractall(_krt_dir().parent)
    if sys.platform.startswith("linux"):  # the library ships under its platform name
        shutil.copy2(_krt_dir() / "rust_router" / "grid_router-linux-x86_64.so",
                     _krt_dir() / "rust_router" / "grid_router.so")
    _pip(krt["packages"])
    done.append("KiCadRoutingTools " + krt["version"])
    _pip(pins["java"]["packages"])
    done.append("Java runtime")

    if orthoroute:
        pin = pins["orthoroute"]
        archive = download(pin["url"], pin["sha256"], home() / "dl" / f"orthoroute-v{pin['version']}.tar.gz")
        if not (home() / "orthoroute" / f"OrthoRoute-{pin['version']}" / "main.py").exists():
            with tarfile.open(archive) as t:
                t.extractall(home() / "orthoroute", filter="data")
        _pip(pin["packages"])
        done.append("OrthoRoute " + pin["version"])
    return done
