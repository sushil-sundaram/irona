"""`irona route critical` and `irona route auto`. Routers work on copies in a scratch folder; only tracks and vias
come back to the project's board."""

import fnmatch
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import circuit, kicad_cli
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir
from irona.layout import settings as layout_settings
from irona.layout.commands import _backup, _kicad_python, _project
from irona import rules as rule_packs
from irona.rules.kicad_files import netclass_values
from irona.route import exchange, select, tools

Findings = List[Dict[str, Any]]
CLASHES = ("KICAD_SHORTING_ITEMS", "KICAD_CLEARANCE", "KICAD_TRACKS_CROSSING")
MAX_PASSES = 20  # Freerouting's own pass limit
STOP_GRACE_S = 120  # to start Java and to save what it has after its own time limit


def nets_in(description: str, known: List[str]) -> List[str]:
    """The known nets named in KiCad's item descriptions (`Track [NET] on F.Cu`), in the order they appear.
    Matching whole `[name]` strings copes with names that hold brackets themselves."""
    return sorted((n for n in known if f"[{n}]" in description), key=lambda n: description.index(f"[{n}]"))


def edge_clearance(pro: Dict[str, Any], dru: str) -> float:
    """How far copper must stay from the board edge, as KiCad's DRC will judge it. Custom rules replace the
    project's setting; the routers take one number, so it is the widest of them. They are told neither by the DSN."""
    custom = [float(v) for v in re.findall(r"\(constraint\s+edge_clearance\s+\(min\s+([\d.]+)mm\)", dru)]
    if custom:
        return max(custom)
    set_to = ((pro.get("board") or {}).get("design_settings") or {}).get("rules", {}).get("min_copper_edge_clearance")
    return 0.5 if set_to is None else float(set_to)  # KiCad's own default


def board_rules(pro_file: Path) -> Dict[str, float]:
    """The Default net class, raised to the board minimums."""
    pro = json.loads(pro_file.read_text(encoding="utf-8")) if pro_file.exists() else {}
    classes = (pro.get("net_settings") or {}).get("classes") or []
    default = next((c for c in classes if c.get("name") == "Default"), {})
    mins = ((pro.get("board") or {}).get("design_settings") or {}).get("rules") or {}
    floor = {"clearance": "min_clearance", "track_width": "min_track_width",
             "via_diameter": "min_via_diameter", "via_drill": "min_through_hole_diameter"}
    base = {"clearance": 0.2, "track_width": 0.25, "via_diameter": 0.6, "via_drill": 0.3}
    out = {k: max(float(default.get(k) or v), float(mins.get(floor[k]) or 0)) for k, v in base.items()}
    dru = pro_file.with_suffix(".kicad_dru")
    out["edge_clearance"] = edge_clearance(pro, dru.read_text(encoding="utf-8") if dru.exists() else "")
    return out


class Job:
    """One project's board, its settings and a scratch copy to work on."""

    def __init__(self, project_dir: Path):
        self.project, name, self.data = _project(project_dir)
        self.pcb = self.project / f"{name}.kicad_pcb"
        self.pro = self.project / f"{name}.kicad_pro"
        if not self.pcb.exists():
            raise MissingInput(f"{self.pcb} not found: run `irona board init` first")
        self.cfg = select.load_settings(self.project)
        self.board = Board(self.pcb)
        self.layers = len(self.board.copper_layers)
        self.zone_nets = {z["net_name"] for z in self.board.zones if z["net_name"]}
        self.work = scratch_dir("irona-route-")
        self.copy = self.work / self.pcb.name
        for extra in (self.pcb, self.pro, self.project / f"{name}.kicad_dru"):
            if extra.exists():
                shutil.copy2(extra, self.work / extra.name)

        sim = self.project / "irona-sim.json"
        currents = json.loads(sim.read_text(encoding="utf-8")).get("load_currents_A", {}) if sim.exists() else {}
        self.currents = {n: float(a) for n, a in currents.items()}
        self.rules = self._rules()
        self.ruleset = rule_packs.load(self.project, layers=self.layers)

    def _rules(self) -> Dict[str, float]:
        return board_rules(self.pro)

    def class_clearance(self, net: str) -> float:
        """The most clearance a net class of this net asks for."""
        return self._class_value(net, "clearance")

    def _class_width(self, net: str) -> float:
        """The widest track of the net classes this net is assigned to."""
        return self._class_value(net, "track_width")

    def _class_value(self, net: str, key: str) -> float:
        classes, patterns = netclass_values(self.pro)
        pro = json.loads(self.pro.read_text(encoding="utf-8")) if self.pro.exists() else {}
        assigned = ((pro.get("net_settings") or {}).get("netclass_assignments") or {}).get(net) or []
        names = [assigned] if isinstance(assigned, str) else list(assigned)
        names += [cls for pattern, cls in patterns if fnmatch.fnmatchcase(net, pattern)]
        return max([float(classes.get(n, {}).get(key) or 0) for n in names], default=0.0)

    def width(self, net: str) -> float:
        need = select.width_for(self.currents.get(net, 0), self.cfg["temp_rise_c"], 1.0)
        return max(self.rules["track_width"], self._class_width(net), need)

    def edit(self, out: str, **spec) -> Path:
        """Applies copper changes to the scratch board, writing `out` beside it."""
        dest = self.work / out / self.pcb.name
        dest.parent.mkdir(exist_ok=True)
        for extra in self.work.glob("*.kicad_[pd]r[ou]"):
            shutil.copy2(extra, dest.parent / extra.name)
        script = self.work / "kicad_script.py"
        shutil.copy2(Path(__file__).with_name("kicad_script.py"), script)
        (self.work / "spec.json").write_text(json.dumps({"board": str(self.copy), "out": str(dest), **spec}),
                                             encoding="utf-8")
        r = subprocess.run(_kicad_python([self.work]) + [str(script), str(self.work / "spec.json")],
                           capture_output=True, text=True, timeout=900)
        if r.returncode != 0 or not dest.exists():
            msg = "\n".join(l for l in (r.stderr + r.stdout).splitlines() if "Gtk" not in l).strip()
            raise RuntimeError(f"KiCad could not change the board (exit {r.returncode}): {msg[-600:]}")
        shutil.copy2(dest, self.copy)
        return dest

    def check(self) -> Tuple[Findings, Dict[str, List[float]]]:
        """(KiCad's errors, {unrouted net: position}) for the scratch board."""
        found, _ = kicad_cli.drc(self.copy)
        known = sorted({p["net_name"] for p in self.board.pads if p["net_name"]})
        errors = [f for f in found if f["bucket"] == "your_call" and f["code"] != "KICAD_UNCONNECTED_ITEMS"]
        open_nets: Dict[str, List[float]] = {}
        for f in found:
            if f["code"] == "KICAD_UNCONNECTED_ITEMS":
                for net in nets_in(f["ref"], known)[:1]:
                    open_nets.setdefault(net, f.get("at"))
        return errors, open_nets

    def write(self) -> None:
        _backup(self.project, self.pcb)
        shutil.copy2(self.copy, self.pcb)


def _rules_broken(before: Findings, after: Findings) -> Findings:
    """The routers are not given `.kicad_dru` rules: a result that breaks more of them than before is not written."""
    count = lambda found: sum("(rule '" in f["message"] for f in found)  # noqa: E731  KiCad names a custom rule so
    more = count(after) - count(before)
    if more <= 0:
        return []
    return [finding("", "CUSTOM_RULES_BROKEN", "your_call",
                    f"The routed board breaks your .kicad_dru rules in {more} more places (listed here): the routers "
                    f"do not read those rules, so the board was not written. Route those nets by hand first, lock "
                    f"them, then run this again.")]


def _custom_rules_before(job: "Job") -> Findings:
    return job.check()[0] if job.pcb.with_suffix(".kicad_dru").exists() else []


def _unrouted(open_nets: Dict[str, List[float]], wanted=None) -> Findings:
    return [finding(net, "UNROUTED", "your_call", "Not fully connected.", at=at)
            for net, at in sorted(open_nets.items()) if wanted is None or net in wanted]


def _settings_findings(e: select.SettingsError) -> Findings:
    return [finding("routing.toml", "ROUTE_SETTINGS_INVALID", "your_call", p) for p in e.problems]


def _has_tracks(job: Job, count: int) -> Findings:
    return [finding(job.pcb.name, "BOARD_HAS_TRACKS", "your_call",
                    f"The board already has {count} tracks or vias; in a terminal, --force replaces them (a copy is kept).")]


def route_critical(project_dir: Path, force: bool = False, dry_run: bool = False,
                   keep_locked: bool = False) -> Tuple[Findings, Dict[str, Any]]:
    """`keep_locked` routes around locked copper that is already there instead of refusing the board."""
    try:
        job = Job(project_dir)
    except select.SettingsError as e:
        return _settings_findings(e), {}
    existing = len(job.board.tracks) + len(job.board.vias)
    if keep_locked and not _unlocked_copper(job.pcb.read_text(encoding="utf-8")):
        existing = 0
    if existing and not force:
        return _has_tracks(job, existing), {}
    place_file = job.project / "placement.toml"
    hot: List[str] = []
    if place_file.exists():
        try:
            refs = [c["ref"] for c in job.data["components"]]
            hot = layout_settings.load_placement(place_file, refs).hot_loop
        except layout_settings.SettingsError as e:
            return [finding("placement.toml", "ROUTE_SETTINGS_INVALID", "your_call", p) for p in e.problems], {}
    nets = select.critical_nets(job.data["components"], job.currents, hot, job.zone_nets, job.cfg["critical"],
                                job.cfg["min_current_a"])
    # KiCadRoutingTools has one clearance for everything: nets that need more room are Freerouting's
    nets = [n for n in nets if not spaced(job.ruleset, n)]
    info: Dict[str, Any] = {"nets": nets, "written": False}
    if not nets:
        return [finding("", "NO_CRITICAL_NETS", "suggested", "No net is critical; nothing to do.")], info

    script, python = tools.krt_script(), tools.python()
    if existing:
        job.edit("clean", remove="all")
    before = _custom_rules_before(job)
    source = job.work / "source.kicad_pcb"
    shutil.copy2(job.copy, source)
    for extra in job.work.glob("*.kicad_[pd]r[ou]"):
        shutil.copy2(extra, source.with_suffix(extra.suffix))
    routed = job.work / "krt" / job.pcb.name
    routed.parent.mkdir()
    r = job.rules
    cmd = [python, "-B", str(script), str(source), str(routed), "--nets", *nets, "--layers", "F.Cu", "B.Cu",
           "--power-nets", *nets, "--power-nets-widths", *[f"{job.width(n):g}" for n in nets],
           "--track-width", f"{r['track_width']:g}", "--clearance", f"{r['clearance']:g}",
           "--via-size", f"{r['via_diameter']:g}", "--via-drill", f"{r['via_drill']:g}",
           "--escalation", "off", "--board-edge-clearance", f"{r['edge_clearance']:g}", "--no-stub-layer-swap"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=job.cfg["time_limit_s"], cwd=job.work,
                              env=tools.env())
    except subprocess.TimeoutExpired:
        return [finding("", "ROUTER_TIMEOUT", "needs_a_look",
                        f"KiCadRoutingTools did not finish in {job.cfg['time_limit_s']} s; board unchanged.")], info
    if proc.returncode != 0 or not routed.exists():
        raise RuntimeError(f"KiCadRoutingTools failed (exit {proc.returncode}): {(proc.stdout + proc.stderr)[-600:]}")

    copper = exchange.new_copper(source, routed)
    info.update(tracks=len(copper["tracks"]), vias=len(copper["vias"]),
                widths_mm={n: job.width(n) for n in nets})
    if dry_run:
        info["copper"] = copper  # what a preview draws and accepting it would add
    job.edit("locked", lock=True, **copper)
    errors, open_nets = job.check()
    broken = _rules_broken(before, errors)
    findings = errors + broken + _unrouted(open_nets, set(nets))
    done = [n for n in nets if n not in open_nets]
    findings.append(finding(job.pcb.name, "ROUTED", "suggested",
                            f"{'Would route' if dry_run else 'Routed'} and locked {len(done)} of {len(nets)} critical nets: {', '.join(done) or 'none'}."))
    if not (dry_run or broken):
        job.write()
        info["written"] = True
    return findings, info


def _no_planes(job: Job) -> Findings:
    if job.layers < 4 or job.zone_nets:
        return []
    return [finding("", "NO_PLANES", "suggested",
                    f"The board has {job.layers} copper layers and no zones, so ground and power are routed as "
                    f"tracks. Add planes first ([[zone]] in board.toml, or in KiCad); routing is much easier then.")]


_NAME = r'("[^"]*"|[^\s()]+)'  # a DSN name, quoted when it has spaces or brackets


def keep_planes(dsn: str) -> str:
    """The DSN with each inner layer that is mostly plane marked `power`, so that no signals are routed across it:
    KiCad says `signal` for every layer, and tracks and their gaps cut a plane into pieces."""
    def area(points) -> float:  # of the box around each "x y x y ..." run, added up
        total = 0.0
        for run in points:
            n = [float(v) for v in run.split()]
            total += (max(n[0::2]) - min(n[0::2])) * (max(n[1::2]) - min(n[1::2]))
        return total

    edge = re.search(r"\(boundary\s*\(path pcb 0\s+([^()]*)\)", dsn)
    planes: Dict[str, List[str]] = {}
    for m in re.finditer(r"\(plane\s+" + _NAME + r"\s+\(polygon\s+" + _NAME + r"\s+\S+\s+([^()]*)\)", dsn):
        planes.setdefault(m.group(2), []).append(m.group(3))
    layer = re.compile(r"(\(layer\s+" + _NAME + r"\s*\(type\s+)signal\)")
    inner = [m.group(2) for m in layer.finditer(dsn)][1:-1]
    mostly = {n for n in inner if edge and area(planes.get(n, [])) >= area([edge.group(1)]) / 2}
    return layer.sub(lambda m: m.group(1) + ("power)" if m.group(2) in mostly else "signal)"), dsn)


_CLASS = re.compile(r"\(class\s+")


def _block(text: str, start: int) -> str:
    """The bracketed expression starting at `start`; brackets inside quoted names do not count."""
    depth, quoted = 0, False
    for i in range(start, len(text)):
        c = text[i]
        if c == '"':
            quoted = not quoted
        elif not quoted and c in "()":
            depth += 1 if c == "(" else -1
            if not depth:
                return text[start:i + 1]
    raise ValueError("unbalanced DSN")


def spaced(rs, net: str) -> bool:
    """Whether the rules ask more than the usual clearance around this net, for its voltage or an [[isolation]]."""
    return rs.voltage_between(net, "") > 0 and rs.clearance_between(net, "", True) > rs.clearance(True) + 1e-9 or any(
        net == p or fnmatch.fnmatchcase(net, p) for a, b, _ in rs.isolation() for p in a + b)


def isolate(dsn: str, rs) -> str:
    """The DSN with the clearances of the voltage and [[isolation]] rules, which KiCad's export leaves out: nets that
    need more room get classes of their own, and each pair of classes its class-to-class clearance."""
    groups = rs.isolation() if rs else []
    if not groups and not (rs and rs.voltage_bands()):
        return dsn

    def kind(net: str) -> tuple:
        return (rs.net_voltage(net),) + tuple(any(net == p or fnmatch.fnmatchcase(net, p) for p in side)
                                              for a, b, _ in groups for side in (a, b))

    def apart(a: str, b: str) -> int:  # um; 0 when the class rules already say enough
        mm = rs.clearance_between(a, b, True)
        return round(mm * 1000) if mm > rs.clearance(True) + 1e-9 else 0

    plain = (0.0,) + (False,) * (2 * len(groups))
    made: List[Tuple[str, str]] = []  # (class as written, one of its nets)
    at = 0
    while True:
        found = _CLASS.search(dsn, at)
        if not found:
            break
        old = _block(dsn, found.start())
        # names come first, then (circuit ...) and (rule ...); a quoted name may hold brackets
        head = re.match(r"\(class(?:\s+" + _NAME + r")*\s*", old).end()
        body = old[head:-1]
        name, *nets = re.findall(_NAME, old[len("(class"):head])
        kinds: Dict[tuple, List[str]] = {}
        for net in nets:
            kinds.setdefault(kind(net.strip('"')), []).append(net)
        blocks = []
        for n, (key, members) in enumerate(sorted(kinds.items())):
            label = name if key == plain else f'"{name.strip(chr(34))}~{n}"'
            within = apart(members[0].strip('"'), members[-1].strip('"'))
            own = body
            if within:
                own = re.sub(r"\(clearance\s+([\d.]+)\)",
                             lambda m: f"(clearance {max(float(m.group(1)), within):g})", body, count=1)
            blocks.append(f"(class {label} {' '.join(members)}\n      {own})")
            made.append((label, members[0].strip('"')))
        new = "\n    ".join(blocks) or old
        dsn = dsn[:found.start()] + new + dsn[found.start() + len(old):]
        at = found.start() + len(new)
    pairs = [f"(class_class (classes {a} {b}) (rule (clearance {um})))"
             for i, (a, na) in enumerate(made) for b, nb in made[i + 1:] for um in [apart(na, nb)] if um]
    if pairs:
        start = dsn.index("(network")
        end = start + len(_block(dsn, start)) - 1
        dsn = dsn[:end] + "  " + "\n    ".join(pairs) + "\n  " + dsn[end:]
    return dsn


def _freerouting(job: Job, passes: int = MAX_PASSES) -> Optional[Findings]:
    """Routes what is left on the scratch board. Returns findings only when it could not."""
    jar, java = tools.freerouting_jar(), tools.java()
    dsn, ses = job.work / "board.dsn", job.work / "board.ses"
    job.edit("dsn", dsn=str(dsn))
    dsn.write_text(isolate(keep_planes(dsn.read_text(encoding="utf-8")), getattr(job, "ruleset", None)), encoding="utf-8")
    limit = int(job.cfg["time_limit_s"])
    cmd = [java, "-Dgui.enabled=false", "-jar", str(jar), "--usage_and_diagnostic_data.disable_analytics=true",
           "-de", str(dsn), "-do", str(ses), "-mp", str(passes),
           "--router.automatic_neckdown=false",  # no thinner than the rules
           f"--router.copper_to_edge_clearance_um={round(job.rules['edge_clearance'] * 1000)}",
           f"--router.job_timeout={limit // 3600:02}:{limit % 3600 // 60:02}:{limit % 60:02}"]
    if not job.cfg["optimize"]:  # it takes minutes to tidy copper and connects nothing more
        cmd.append("--router.optimizer.enabled=false")
    late = f"Freerouting did not finish in {limit} s; board unchanged."
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=limit + STOP_GRACE_S, cwd=job.work)
    except subprocess.TimeoutExpired:
        return [finding("", "ROUTER_TIMEOUT", "needs_a_look", late)]
    if "state: TIMED_OUT" in proc.stdout + proc.stderr:
        if not ses.exists():
            return [finding("", "ROUTER_TIMEOUT", "needs_a_look", late)]
        job.edit("routed", ses=str(ses))  # only to say what was left
        open_nets = job.check()[1]
        return [finding("", "ROUTER_TIMEOUT", "needs_a_look",
                        f"{late[:-1]}, with {len(open_nets)} nets still unrouted. Raise time_limit_s in "
                        f"routing.toml, or look at those nets.")] + _unrouted(open_nets)
    if not ses.exists():
        raise RuntimeError(f"Freerouting wrote no result (exit {proc.returncode}): "
                           f"{(proc.stdout + proc.stderr)[-600:]}")
    job.edit("routed", ses=str(ses))
    return None


def _orthoroute(job: Job, nets: List[str]) -> Tuple[Findings, Dict[str, Any]]:
    main, python = tools.orthoroute_main(), tools.python()
    orp, ors = job.work / "board.ORP", job.work / "board.ORS"
    exchange.write_orp(job.copy, nets, job.layers, job.rules, orp)
    gpu = subprocess.run([python, "-c", "import cupy; cupy.arange(2).sum()"], capture_output=True,
                         env=tools.env()).returncode == 0
    try:
        proc = subprocess.run([python, "-B", str(main), "headless", str(orp), "-o", str(ors),
                               "--use-gpu" if gpu else "--cpu-only"], capture_output=True, text=True,
                              timeout=job.cfg["time_limit_s"], cwd=job.work, env=tools.env())
    except subprocess.TimeoutExpired:
        return [finding("", "ROUTER_TIMEOUT", "needs_a_look",
                        f"OrthoRoute did not finish in {job.cfg['time_limit_s']} s; left to Freerouting.")], {}
    if proc.returncode != 0 or not ors.exists():
        raise RuntimeError(f"OrthoRoute failed (exit {proc.returncode}): {(proc.stdout + proc.stderr)[-600:]}")
    copper = exchange.read_ors(ors, {n: job.width(n) for n in nets}, job.rules)
    job.edit("ortho", **copper)

    errors, _ = job.check()
    bad = sorted({n for f in errors if f["code"] in CLASHES for n in nets_in(f["ref"], nets)})
    if bad:
        job.edit("declashed", remove_nets=bad)
    blind = sum(1 for v in copper["vias"] if set(v["layers"]) != {"F.Cu", "B.Cu"} and v["net"] not in bad)
    findings = []
    if blind:
        findings.append(finding("", "BLIND_VIAS", "your_call",
                                f"OrthoRoute used {blind} blind or buried vias; check your fab makes them."))
    return findings, {"gpu": gpu, "orthoroute_nets": len(nets), "given_to_freerouting": bad}


def route_auto(project_dir: Path, router: str = "auto", force: bool = False,
               dry_run: bool = False, passes: int = MAX_PASSES) -> Tuple[Findings, Dict[str, Any]]:
    try:
        job = Job(project_dir)
    except select.SettingsError as e:
        return _settings_findings(e), {}
    if router == "orthoroute" and job.layers < 4:
        return [finding("", "ROUTER_NEEDS_LAYERS", "your_call",
                        f"OrthoRoute needs at least 4 copper layers; this board has {job.layers}.")], {}
    unlocked = job.pcb.read_text(encoding="utf-8")
    loose = _unlocked_copper(unlocked)
    if loose and not force:
        return _has_tracks(job, loose), {}

    pads: Dict[str, int] = {}
    for p in job.board.pads:
        if p["net_name"]:
            pads[p["net_name"]] = pads.get(p["net_name"], 0) + 1
    if loose:
        job.edit("clean", remove="unlocked")
    before = _custom_rules_before(job)
    started = {t["net_name"] for t in Board(job.copy).tracks}  # what stays is locked
    nets = sorted(n for n, k in pads.items() if k > 1 and n not in job.zone_nets and n not in started)
    if router == "auto":
        router = "orthoroute" if len(nets) > job.cfg["orthoroute_above"] and job.layers >= 4 else "freerouting"

    info: Dict[str, Any] = {"router": router, "nets": len(nets), "written": False}
    findings: Findings = _no_planes(job)
    if router == "orthoroute":
        found, more = _orthoroute(job, nets)
        findings += found
        info.update(more)
    failed = _freerouting(job, passes)
    if failed:
        return findings + failed, info

    errors, open_nets = job.check()
    broken = _rules_broken(before, errors)
    findings += errors + broken + _unrouted(open_nets)
    after = Board(job.copy)
    info.update(tracks=len(after.tracks), vias=len(after.vias), unrouted=sorted(open_nets))
    findings.append(finding(job.pcb.name, "ROUTED", "suggested",
                            f"{router}: {len(after.tracks)} tracks, {len(after.vias)} vias, "
                            f"{len(open_nets)} nets unrouted."))
    if not (dry_run or broken):
        job.write()
        info["written"] = True
    return findings, info


def _unlocked_copper(text: str) -> int:
    from irona import sexpr
    root = sexpr.parse(text)
    return sum(1 for n in root[1:] if isinstance(n, list) and n and n[0] in ("segment", "arc", "via")
               and sexpr.value(sexpr.child(n, "locked")) != "yes")


def install(orthoroute: bool = False) -> Tuple[Findings, Dict[str, Any]]:
    done = tools.install(orthoroute)
    return [finding("", "ROUTERS_INSTALLED", "suggested", f"Installed in {tools.home()}: {', '.join(done)}.")], {
        "installed": done}
