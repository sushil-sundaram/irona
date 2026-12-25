"""
The command contract every `irona` engine command follows (docs/IRONA_NEXT.md §2.1), so a person, a pipeline
or an MCP client can run it the same way:

- Arguments: the project folder, then options. No prompts; nothing is read from standard input.
- Standard output: one JSON finding per line: `ref`, `code`, `bucket`, `message`, `fixable` (plus `at` when the
  finding has a board position).
    bucket `your_call`    blocks approval; a person can waive it with a reason
           `suggested`    advisory
           `needs_a_look` the engine crashed or the input is out of its scope
- Exit codes: 0 the engine ran (errors are findings, not failures), 1 the tool crashed, 10 a required tool or
  input is missing.
- `--out FILE` writes a result file (`result()` below).
- Scratch files go under $TMPDIR (`scratch_dir()`), never in the project folder.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SCHEMA = 1
EXIT_OK, EXIT_CRASH, EXIT_MISSING = 0, 1, 10
BUCKETS = ("your_call", "suggested", "needs_a_look")

# Files whose contents decide an engine's result; their digest identifies the input.
INPUT_PATTERNS = ("*.kicad_pro", "*.kicad_sch", "*.kicad_pcb", "*_netlist.json", "circuit.json", "circuit.toml", "board.toml", "placement.toml", "routing.toml", "sim.toml", "sym-lib-table",
                  "fp-lib-table", "irona-sim.json", "rules/*.yaml", "placement.yaml", "board.yaml")


class MissingInput(Exception):
    """A required tool or input is missing (exit 10)."""


def finding(ref: str, code: str, bucket: str, message: str, fixable: bool = False,
            at: Optional[Iterable[float]] = None) -> Dict[str, Any]:
    if bucket not in BUCKETS:
        raise ValueError(f"unknown bucket {bucket!r}")
    f = {"ref": ref or "", "code": code, "bucket": bucket, "message": message, "fixable": bool(fixable)}
    if at is not None:
        f["at"] = [round(float(v), 4) for v in at]
    return f


def bucket_for(severity: str) -> str:
    return "your_call" if severity.upper() == "ERROR" else "suggested"


def input_digest(project_dir: Path) -> str:
    """sha256 over the project's input files (relative name + contents), in a stable order."""
    project_dir = Path(project_dir)
    files = sorted({p for pat in INPUT_PATTERNS for p in project_dir.glob(pat) if p.is_file()})
    h = hashlib.sha256()
    for p in files:
        h.update(p.relative_to(project_dir).as_posix().encode() + b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return "sha256:" + h.hexdigest()


def scratch_dir(prefix: str = "irona-") -> Path:
    """A fresh folder under $TMPDIR for solver and exchange files."""
    return Path(tempfile.mkdtemp(prefix=prefix))


# --------------------------------------------------------------------------- tool versions
def _first_version(text: str) -> Optional[str]:
    m = re.search(r"\d+(?:\.\d+)+(?:[-+.\w]*)?", text or "")
    return m.group(0) if m else None


def _run(cmd: List[str], timeout: float = 30) -> Optional[str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    lines = [ln for ln in out.splitlines() if ln.strip() and "Gtk" not in ln and "Gdk" not in ln]
    return "\n".join(lines) if r.returncode == 0 or lines else None


def _simcraft_exe() -> Optional[str]:
    exe = shutil.which("simcraft")
    if exe:
        return exe
    for p in (Path.home() / "simcraft/target/release/simcraft", Path.home() / ".cargo/bin/simcraft"):
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _freerouting_jar() -> Optional[Path]:
    env = os.environ.get("IRONA_FREEROUTING_JAR")
    candidates = [Path(env)] if env else []
    candidates += sorted((Path.home() / ".local/share/irona/freerouting").glob("freerouting*.jar"))
    return next((p for p in candidates if p.is_file()), None)


def tool_versions() -> Dict[str, Optional[str]]:
    """Versions of the external tools Irona can drive; None when the tool is not found."""
    from irona import __version__
    from irona.docs import find_kicad_cli

    out: Dict[str, Optional[str]] = {"irona": __version__}
    cli = find_kicad_cli()
    out["kicad"] = _first_version(_run(cli + ["version"])) if cli else None
    kibot = shutil.which("kibot")
    out["kibot"] = _first_version(_run([kibot, "--version"])) if kibot else None
    from irona.sim.simcraft import find_binary

    sc = find_binary()
    out["simcraft"] = _first_version(_run([sc, "--version"])) if sc else None
    ng = shutil.which("ngspice")
    out["ngspice"] = _first_version(_run([ng, "--version"])) if ng else None
    java = shutil.which("java")
    out["java"] = _first_version(_run([java, "-version"])) if java else None
    jar = _freerouting_jar()
    out["freerouting"] = (_first_version(jar.name) or "unknown") if jar else None
    return out


# --------------------------------------------------------------------------- running an engine
def result(command: str, project_dir: Path, status: str, findings: List[Dict[str, Any]], data: Any,
           versions: Optional[Dict[str, Optional[str]]] = None, packs: Optional[List[str]] = None) -> Dict[str, Any]:
    from irona import __version__

    return {
        "schema": SCHEMA,
        "command": command,
        "irona": __version__,
        "versions": versions or {},
        "packs": packs or [],
        "input_digest": input_digest(project_dir) if project_dir and Path(project_dir).is_dir() else None,
        "status": status,
        "counts": {"error": sum(f["bucket"] == "your_call" for f in findings),
                   "warning": sum(f["bucket"] == "suggested" for f in findings)},
        "findings": findings,
        "data": data,
    }


EngineFn = Callable[[], Tuple[List[Dict[str, Any]], Any]]


def run(command: str, project_dir: Optional[Path], engine: EngineFn, out: Optional[str] = None,
        versions: Optional[Dict[str, Optional[str]]] = None, stdout=None, packs: Optional[List[str]] = None) -> int:
    """Runs `engine()` -> (findings, data), prints the findings as JSON lines, writes --out, returns the exit code."""
    stdout = stdout or sys.stdout
    try:
        findings, data = engine()
        status = "fail" if any(f["bucket"] in ("your_call", "needs_a_look") for f in findings) else "pass"
        code = EXIT_OK
    except MissingInput as e:
        findings, data, status, code = [finding("", "MISSING_INPUT", "needs_a_look", str(e))], None, "skipped", EXIT_MISSING
    except Exception as e:  # the contract turns a crash into a finding plus exit 1
        tb = traceback.format_exc(limit=3)
        findings = [finding("", "CRASH", "needs_a_look", f"{type(e).__name__}: {e}")]
        data, status, code = {"traceback": tb}, "fail", EXIT_CRASH
    for f in findings:
        stdout.write(json.dumps(f, ensure_ascii=False) + "\n")
    stdout.flush()
    if out:
        doc = result(command, Path(project_dir) if project_dir else None, status, findings, data, versions, packs)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
    return code
