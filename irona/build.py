"""`irona build`: one command from a circuit to factory files.

Everything happens on a copy of the project. The schematic is drawn or brought up to date, the board is made, many
layouts are routed and the best one that passes KiCad's own checks is taken. Only then do the files go into the
project; a circuit that cannot be finished leaves the project as it was. While it runs, a small progress file says
how far it has got, and stopping the command stops the routers with it."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import circuit, contract, kicad_cli, rules
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir

Findings = List[Dict[str, Any]]
WORKER = "IRONA_BUILD_WORKER"
STOP_GRACE_S = 5
# Loosest limits a finished board may be checked against, mm: an ordinary two-layer process.
FLOORS = {"track_width": 0.127, "clearance": 0.127, "hole": 0.2, "edge_clearance": 0.2}
BOARD_LIMITS = {"min_track_width": "track_width", "min_clearance": "clearance",
                "min_through_hole_diameter": "hole", "min_copper_edge_clearance": "edge_clearance"}
CLASS_LIMITS = {"track_width": "track_width", "clearance": "clearance", "via_drill": "hole"}
DRU_LIMITS = {"track_width": "track_width", "clearance": "clearance", "hole_size": "hole",
              "edge_clearance": "edge_clearance"}
_SKIP = shutil.ignore_patterns("irona-out", ".git", "*.lck", "*-backups", "*.bak", "*.kicad_prl")


# --------------------------------------------------------------------------- progress
class Progress:
    """The progress file, replaced in one step so that a reader never sees half of one."""

    def __init__(self, path: Path):
        self.path, self.began = Path(path), time.time()
        self.state: Dict[str, Any] = {"schema": 1, "state": "running", "step": "start", "layouts": 0, "tried": 0,
                                      "passed": 0, "best": None}

    def write(self, **changes: Any) -> None:
        self.state.update(changes, seconds=round(time.time() - self.began, 1))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        os.replace(temp, self.path)


def _layout_progress(progress: Progress, folder: Path, board_name: str):
    """What `search` calls as each layout ends."""
    from irona.layout.explore import score
    done: Dict[int, Dict[str, Any]] = {}

    def note(result: Dict[str, Any], total: int) -> None:
        done[result["layout"]] = result
        base = done.get(0, {})
        good = [r for r in done.values() if r["ok"]]
        best = min(good, key=lambda r: (score(r, base), r["layout"]), default=None)
        progress.write(layouts=total, tried=len(done), passed=len(good), best=None if best is None else {
            "layout": best["folder"], "score": score(best, base) if "total_mm" in base else None,
            "board": str(folder / best["folder"] / board_name)})

    return note


# --------------------------------------------------------------------------- checks
def _without_switched_off(pro: Path) -> List[str]:
    """Turns every rule of a scratch project file back to KiCad's default and drops its exclusions. Returns what
    was excluded."""
    data = json.loads(pro.read_text(encoding="utf-8"))
    excluded: List[str] = []
    for section, severities, exclusions in (
            ((data.get("board") or {}).get("design_settings") or {}, "rule_severities", "drc_exclusions"),
            (data.get("erc") or {}, "rule_severities", "erc_exclusions")):
        section.pop(severities, None)
        excluded += [str(e) for e in section.pop(exclusions, []) or []]
    pro.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return excluded


def loose_limits(pro: Path, dru: Path) -> Findings:
    """Limits looser than the floors, and rules switched off in the rules file."""
    data = json.loads(pro.read_text(encoding="utf-8")) if pro.exists() else {}
    found: List[Tuple[str, str, float]] = []
    board = ((data.get("board") or {}).get("design_settings") or {}).get("rules") or {}
    for key, floor in BOARD_LIMITS.items():
        if key in board and float(board[key]) < FLOORS[floor] - 1e-9:
            found.append((pro.name, key, float(board[key])))
    for cls in (data.get("net_settings") or {}).get("classes") or []:
        for key, floor in CLASS_LIMITS.items():
            if cls.get(key) is not None and float(cls[key]) < FLOORS[floor] - 1e-9:
                found.append((pro.name, f"net class {cls.get('name')} {key}", float(cls[key])))
    text = dru.read_text(encoding="utf-8") if dru.exists() else ""
    for kind, floor in DRU_LIMITS.items():
        for value in re.findall(rf"\(constraint\s+{kind}\s+\(min\s+([\d.]+)mm\)", text):
            if float(value) < FLOORS[floor] - 1e-9:
                found.append((dru.name, kind, float(value)))
    out = [finding(where, "LIMIT_TOO_LOOSE", "your_call",
                   f"{what} is {value:g} mm; a finished board is not checked against less than "
                   f"{FLOORS[BOARD_LIMITS.get(what) or CLASS_LIMITS.get(what.split()[-1]) or DRU_LIMITS[what]]:g} mm.")
           for where, what, value in found]
    if re.search(r"\(severity\s+ignore\)", text):
        out.append(finding(dru.name, "RULE_SWITCHED_OFF", "your_call", "A custom rule is set to ignore."))
    return out


def strict_check(project: Path, name: str) -> Tuple[Findings, Dict[str, Any]]:
    """KiCad's DRC (all severities, zones refilled, compared with the schematic) with no rule switched off.
    Anything it reports, warnings included, is in the findings."""
    work = scratch_dir("irona-check-") / project.name
    shutil.copytree(project, work, ignore=_SKIP)
    pro, dru = work / f"{name}.kicad_pro", work / f"{name}.kicad_dru"
    findings = loose_limits(pro, dru)
    if pro.exists():
        findings += [finding(pro.name, "RULE_EXCLUDED", "your_call", f"The project excludes a violation: {e}")
                     for e in _without_switched_off(pro)]
    found, data = kicad_cli.drc(work / f"{name}.kicad_pcb", parity=True)
    return findings + found, data


def _fail_all(findings: Findings) -> Findings:
    """KiCad's warnings stop a finished board too."""
    return [dict(f, bucket="your_call") for f in findings]


# --------------------------------------------------------------------------- schematic and board
def _schematic(stage: Path, name: str, fresh: bool) -> Findings:
    """Draws the schematic from circuit.toml, or carries the model's changes into the one that is there; writes
    circuit.json; then KiCad's ERC, warnings included."""
    from irona import schedit
    from irona.schgen.build import build as draw
    from irona.layout.commands import write_project_file
    from irona.schgen.model import MODEL_FILE

    sch, model = stage / f"{name}.kicad_sch", stage / MODEL_FILE
    findings: Findings = []
    if model.exists():
        if fresh or not sch.exists():
            findings, _ = draw(stage, None, force=True)
        else:
            findings, _ = schedit.sync(stage, None, False)
            findings += [finding(f["ref"], "SCH_HAS_EXTRA_PART", "your_call",
                                 f"{f['ref']} is in the schematic but not in {MODEL_FILE}: delete it in KiCad, or "
                                 f"run with --fresh to draw the schematic and board again.")
                         for f in findings if f["code"] == "SCH_SYNC_EXTRA"]
    elif not sch.exists():
        raise MissingInput(f"Neither {MODEL_FILE} nor {sch.name} is in the project: nothing to build from")
    if any(f["bucket"] != "suggested" for f in findings):
        return findings
    pro = stage / f"{name}.kicad_pro"
    if not pro.exists():  # without it KiCad does not read the project's library tables
        write_project_file(pro)
    data = circuit.export(sch)
    problems = circuit.check(data)
    if problems:
        return findings + [finding(sch.name, "CIRCUIT_UNUSABLE", "your_call", p) for p in problems]
    circuit.write(data, stage / circuit.CIRCUIT_FILE)
    erc, _ = kicad_cli.erc(sch)
    return findings + _fail_all(erc) + _parts(stage)


def _parts(stage: Path) -> Findings:
    """Pins against the stored datasheet facts, and which parts have no part number to check or buy by."""
    from irona import facts
    from irona.bom import read_parts

    found = [f for f in facts.check(stage) if f["code"] != "PINS_MATCH"]
    found = [dict(f, bucket="suggested") if f["code"] == "FACTS_UNKNOWN" else f for f in found]
    blank = [r["Reference"] for r in read_parts(stage) if not r["MPN"] and not r["LCSC"]]
    if blank:
        found.append(finding(", ".join(blank), "NO_PART_NUMBER", "suggested",
                             f"No part number in the fields of {', '.join(blank)}: add MPN in circuit.toml before "
                             f"ordering."))
    return found


def _board(stage: Path, name: str, fresh: bool) -> Findings:
    """A board from board.toml when there is none; the one that is there, outline, areas and all, otherwise."""
    from irona.layout import commands
    from irona.rules import kicad_files

    pcb = stage / f"{name}.kicad_pcb"
    if fresh or not pcb.exists():
        findings, _ = commands.board_init(stage, force=True)
        return [f for f in findings if f["code"] != "BOARD_WRITTEN"]
    try:
        kicad_files.build(stage, rules.load(stage, layers=len(Board(pcb).copper_layers)))
    except rules.PackError as e:
        return [finding("", "RULES_NOT_BUILT", "your_call", str(e))]
    return []


def _finish(folder: Path, name: str, data: Dict[str, Any]) -> Tuple[Findings, Findings]:
    """Gives the footprints the schematic's fields and finds clear places for the silkscreen labels, then checks
    the board. Returns (notes, what KiCad reports)."""
    from irona.layout.commands import _run_script

    pcb = folder / f"{name}.kicad_pcb"
    fields = {c["ref"]: c.get("fields", {}) for c in data["components"]}
    try:
        height = float(rules.load(folder, layers=len(Board(pcb).copper_layers)).values.get("min_silk_text_height_mm", 0))
    except (rules.PackError, AttributeError, TypeError, ValueError):
        height = 0.0
    hide: List[str] = []
    for _ in range(3):  # a label KiCad still objects to is taken off the silkscreen on the next round
        work = scratch_dir("irona-finish-")
        for f in folder.glob("*.kicad_*"):
            shutil.copy2(f, work / f.name)
        out = work / "finished" / pcb.name
        out.parent.mkdir()
        _run_script({"mode": "finish", "board": str(work / pcb.name), "out": str(out), "fields": fields,
                     "hide": hide, "min_height": height, "report": str(work / "hidden.json")}, work)
        hidden = json.loads((work / "hidden.json").read_text(encoding="utf-8"))
        pro = (folder / f"{name}.kicad_pro").read_bytes()  # saving a board rewrites its project file
        shutil.copy2(out, pcb)
        (folder / f"{name}.kicad_pro").write_bytes(pro)
        found, _ = strict_check(folder, name)
        more = {m.group(1) for f in found if f["code"].startswith("KICAD_SILK")
                for m in re.finditer(r"Reference field of (\S+)", f["ref"])} - set(hidden)
        if not more:
            break
        hide = sorted(set(hidden) | more)
    notes = [finding(r, "LABEL_HIDDEN", "suggested",
                     f"No clear place for the label {r} on the silkscreen; it was hidden.") for r in hidden]
    return notes, found


# --------------------------------------------------------------------------- simulation and factory files
def _simulate(folder: Path) -> Tuple[Findings, Dict[str, str]]:
    from irona.sim import current, simcraft
    from irona.sim import commands as sim

    if not (folder / "sim.toml").exists():
        return [], {"current": "not run: no sim.toml", "dc": "not run: no sim.toml",
                    "thermal": "not run: no sim.toml"}
    findings, _ = current.run(folder)
    ran = {"current": "run"}
    for kind, run in (("dc", sim.run_dc), ("thermal", sim.run_thermal)):
        if not simcraft.find_binary():
            ran[kind] = "not run: SimCraft was not found"
            continue
        try:
            found, _ = run(folder)
            findings += found
            ran[kind] = "run"
        except MissingInput as e:
            ran[kind] = f"not run: {e}"
    return findings, ran


def _factory(folder: Path, out: Path) -> Tuple[Findings, List[str]]:
    from irona.docs import DocumentationGenerator

    docs = DocumentationGenerator(folder, out)
    gerbers = docs.export_gerbers()
    made = [docs.create_fab_package(gerbers), docs.write_bom_csv(), docs.write_positions_csv(),
            docs.export_schematic_pdf()]
    problems = docs.failed + docs.missing
    if not gerbers or not all(made):
        problems = problems or ["a factory file was not written"]
    return ([finding("", "FACTORY_FILES_INCOMPLETE", "your_call", p) for p in problems],
            sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()))


# --------------------------------------------------------------------------- into the project
def publish(stage: Path, project: Path) -> List[str]:
    """Copies the files that changed into the project, keeping what was there under irona-out/build-backup."""
    keep = project / "irona-out" / "build-backup" / time.strftime("%Y%m%d-%H%M%S")
    changed: List[str] = []
    skip = shutil.ignore_patterns("irona-out", ".git", "*.lck", "*-backups", "*.bak", "*.kicad_prl")
    for root, folders, files in os.walk(stage):
        ignored = skip(root, folders + files)
        folders[:] = [d for d in folders if d not in ignored]
        for f in sorted(set(files) - ignored):
            source = Path(root) / f
            relative = source.relative_to(stage)
            target = project / relative
            if target.exists() and target.read_bytes() == source.read_bytes():
                continue
            if target.exists():
                (keep / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, keep / relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + ".irona-new")
            shutil.copy2(source, temp)
            os.replace(temp, target)
            changed.append(relative.as_posix())
    return changed


# --------------------------------------------------------------------------- the whole run
def build(project_dir: Path, candidates: int = 15, jobs: int = 0, seed: int = 1, steps: int = 6000,
          fresh: bool = False, progress_file: Optional[Path] = None) -> Tuple[Findings, Dict[str, Any]]:
    from irona.layout import explore
    from irona.schgen.build import project_name

    project = Path(project_dir).resolve()
    if not project.is_dir():
        raise MissingInput(f"Project folder not found: {project}")
    out = project / "irona-out" / "build"
    progress = Progress(progress_file or out / "progress.json")
    factory = out / "factory"
    data: Dict[str, Any] = {"finished": False, "progress": str(progress.path), "changed": []}
    findings: Findings = []

    def stop_here(found: Findings) -> Tuple[Findings, Dict[str, Any]]:
        all_found = findings + found
        if not any(f["bucket"] != "suggested" for f in all_found):
            all_found.append(finding("", "NOT_FINISHED", "your_call", "The board was not finished."))
        all_found.append(finding("", "PROJECT_UNCHANGED", "suggested", "The project's files were left as they were."))
        progress.write(state="failed", why=[f["message"] for f in all_found if f["bucket"] != "suggested"][:20])
        return all_found, data

    def failed(found: Findings) -> bool:
        return any(f["bucket"] != "suggested" for f in found)

    try:
        progress.write(step="schematic")
        if factory.exists():
            shutil.rmtree(factory)  # factory files are only there when this run finishes
        stage = scratch_dir("irona-build-") / project.name
        shutil.copytree(project, stage, ignore=_SKIP)
        name = project_name(stage)
        found = _schematic(stage, name, fresh)
        if failed(found):
            return stop_here(found)
        findings += found

        progress.write(step="board")
        found = _board(stage, name, fresh)
        if failed(found):
            return stop_here(found)
        findings += found

        progress.write(step="layout")
        layouts = out / "layouts"
        found, info = explore.run(stage, candidates, 0, candidates, jobs, seed, steps, layouts,
                                  on_layout=_layout_progress(progress, layouts, f"{name}.kicad_pcb"))
        if "report" not in info:  # the board could not be placed at all
            if any(f["code"] == "BOARD_OUT_OF_SYNC" for f in found):
                found.append(finding("", "BOARD_NEEDS_REDRAW", "your_call",
                                     "Update the board in KiCad, or run with --fresh to draw it again."))
            return stop_here(found)
        data.update(layouts=str(layouts), layout_report=info["report"])

        progress.write(step="check")
        results = json.loads((layouts / "results.json").read_text(encoding="utf-8"))["layouts"]
        model = circuit.load(stage / circuit.CIRCUIT_FILE)
        chosen, nearest = None, None
        for r in (r for r in results if r["ok"]):
            trial = scratch_dir("irona-trial-") / project.name
            shutil.copytree(stage, trial, ignore=_SKIP)
            for f in (layouts / r["folder"]).glob(f"{name}.kicad_[pd]*"):
                if f.suffix in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
                    shutil.copy2(f, trial / f.name)
            notes, problems = _finish(trial, name, model)
            if not problems:
                chosen = (r, trial, notes)
                break
            nearest = nearest or problems
        if chosen is None:
            if nearest is None:  # nothing met the router's own limits
                best = results[0] if results else {}
                why = [best.get("why", "")] + best.get("over", [])
                if best.get("errors") or best.get("unrouted"):
                    why.append(f"{best.get('errors', 0)} DRC errors, {best.get('unrouted', 0)} nets unrouted")
                return stop_here(found + [finding("", "BEST_LAYOUT", "your_call",
                                                  "The closest layout: " + "; ".join(w for w in why if w) + ".")])
            return stop_here(_fail_all(nearest))
        result, trial, notes = chosen
        findings += notes
        data["layout"] = {k: result.get(k) for k in ("folder", "score", "size_mm", "total_mm", "vias", "drop_mv")}
        data["checks"] = {"erc": 0, "drc": 0, "unconnected": 0, "schematic_parity": 0}

        progress.write(step="simulation")
        found, ran = _simulate(trial)
        data["simulation"] = ran
        if failed(found):
            return stop_here(found)
        findings += found

        progress.write(step="factory files")
        staged = scratch_dir("irona-factory-") / "factory"
        found, files = _factory(trial, staged)
        if failed(found):
            return stop_here(found)

        progress.write(step="writing the project")
        previous = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # not to be stopped with half the files written
        try:
            data["changed"] = publish(trial, project)
            for f in (trial / "irona-out").glob("sim*"):
                target = project / "irona-out" / f.name
                shutil.copytree(f, target, dirs_exist_ok=True) if f.is_dir() else shutil.copy2(f, target)
            shutil.copytree(staged, factory)
        finally:
            signal.signal(signal.SIGTERM, previous)
        data.update(finished=True, factory=str(factory), factory_files=files)
        findings.append(finding(f"{name}.kicad_pcb", "BUILD_FINISHED", "suggested",
                                f"Finished: KiCad reports nothing, and the factory files are in {factory}."))
        progress.write(state="finished", step="done", board=str(project / f"{name}.kicad_pcb"))
        return findings, data
    except BaseException as e:
        progress.write(state="failed", why=[f"{type(e).__name__}: {e}"])
        raise


# --------------------------------------------------------------------------- stopping
def _end(process: subprocess.Popen, sig: int) -> None:
    """Signals the worker and everything it started."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, sig)
        else:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    except (ProcessLookupError, PermissionError):
        pass


def _group_alive(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def supervise(argv: List[str], project_dir: Path, progress_file: Optional[Path], out: Optional[str]) -> int:
    """Runs the build in a process group of its own, so that stopping this command stops every router too."""
    temp = scratch_dir("irona-run-")
    env = dict(os.environ, **{WORKER: "1", "TMPDIR": str(temp)})
    package = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (package, env.get("PYTHONPATH")) if p)
    stopped: List[int] = []

    def stop(number, _frame) -> None:
        stopped.append(number)

    handled = [s for s in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)) if s is not None]
    before = {s: signal.signal(s, stop) for s in handled}
    try:
        worker = subprocess.Popen([sys.executable, "-m", "irona", *argv], env=env, start_new_session=True)
        while worker.poll() is None and not stopped:
            time.sleep(0.2)
        if stopped:
            _end(worker, signal.SIGTERM)
            until = time.time() + STOP_GRACE_S
            while time.time() < until and (worker.poll() is None or (os.name == "posix" and _group_alive(worker.pid))):
                time.sleep(0.1)
            _end(worker, getattr(signal, "SIGKILL", signal.SIGTERM))
            worker.wait()
        else:
            if os.name == "posix":
                _end(worker, signal.SIGKILL)  # nothing should be left, and nothing is
            return worker.returncode if worker.returncode >= 0 else contract.EXIT_CRASH
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)
        shutil.rmtree(temp, ignore_errors=True)

    project = Path(project_dir).resolve()
    path = Path(progress_file or project / "irona-out" / "build" / "progress.json")
    if path.exists():
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("state") == "running":
            state["state"] = "stopped"
            path.with_name(path.name + ".tmp").write_text(json.dumps(state, indent=1), encoding="utf-8")
            os.replace(path.with_name(path.name + ".tmp"), path)
    stop_note = finding("", "BUILD_STOPPED", "needs_a_look", "Stopped before it finished.")
    print(json.dumps(stop_note), flush=True)
    if out:
        doc = contract.result("build", project, "fail", [stop_note], {"finished": False, "progress": str(path)})
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return contract.EXIT_CRASH
