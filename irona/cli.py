"""
Command line entry point (also used by CI):

    python -m irona build  PROJECT                    # circuit to factory files, checked by KiCad
    python -m irona sim    PROJECT [--current NET=AMPS ...] [--power REF=WATTS ...] [--check]
    python -m irona sim    dc|thermal PROJECT [--out FILE]   # SimCraft, inputs from sim.toml
    python -m irona check  PROJECT [--check]          # DRC + ERC (one JSON report)
    python -m irona drc    PROJECT [--out FILE]       # DRC, contract format (one finding per line)
    python -m irona erc    PROJECT [--out FILE]       # ERC, contract format
    python -m irona rules  build|check PROJECT        # rule packs -> .kicad_dru / .kicad_pro; check them
    python -m irona versions                          # versions of KiCad, KiBot, SimCraft, ngspice, ...
    python -m irona ato    ATO_PROJECT PROJECT        # atopile design -> circuit.json
    python -m irona parts  update|search|get|datasheet  # local JLCPCB/LCSC parts library
    python -m irona review PROJECT                    # SI/PI + circuit review
    python -m irona docs   PROJECT                    # report, schematic PDF, Gerbers, BOM, fab zip
    python -m irona mcp    [--project PROJECT]        # MCP server for Claude Code / Desktop / Antigravity
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Dict, List

from irona.project import Project


CHECKS = ("hot-loop", "return-paths", "ipc2221", "ipc2222", "teardrops", "ipc6012", "emc", "dfm")

def _pairs(items: List[str], flag: str) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for item in items or []:
        name, sep, value = item.rpartition("=")
        if not sep or not name:
            raise SystemExit(f"{flag} expects NAME=VALUE, got {item!r}")
        out[name] = float(value)
    return out


def cmd_sim(args) -> int:
    from irona.simulation import BoardSimulator

    if args.target[0] in ("dc", "thermal", "emi", "current") and len(args.target) == 2:
        return _sim_engine(args, args.target[0], Path(args.target[1]))
    if len(args.target) != 1:
        raise SystemExit("usage: irona sim [dc|thermal|emi|current] PROJECT")
    if args.quick or args.mesh is not None or args.out:
        raise SystemExit("--quick, --mesh and --out belong to `irona sim dc` and `irona sim thermal`")
    args.project = Path(args.target[0])
    args.ambient = 25.0 if args.ambient is None else args.ambient
    pr = Project(args.project)
    if not pr.pcb:
        raise SystemExit(f"No .kicad_pcb in {pr.dir}")
    saved = pr.load_sim_inputs() or {}
    currents = _pairs(args.current, "--current") or saved.get("load_currents_A", {})
    power = _pairs(args.power, "--power") or saved.get("power_dissipation_W", {})
    sim = BoardSimulator(pr.pcb, ambient_temp_c=args.ambient)
    if not currents:
        hint = ", ".join(sim.suggested_power_nets()) or ", ".join(sim.routed_nets())
        raise SystemExit(f"No load currents given. Pass --current NET=AMPS (nets: {hint})")
    if args.save:
        pr.save_sim_inputs({"load_currents_A": currents, "power_dissipation_W": power})
    result = sim.evaluate(currents, power)
    print(json.dumps(result, indent=2))
    return 1 if args.check and result["status"] != "PASS" else 0


def _sim_engine(args, kind: str, project: Path) -> int:
    from irona import contract
    from irona.sim import commands

    if args.current or args.power or args.save or args.check or args.ambient is not None:
        raise SystemExit(f"`irona sim {kind}` reads its inputs from sim.toml")
    if args.quick and kind != "thermal":
        raise SystemExit("--quick belongs to `irona sim thermal`")
    if args.mesh is not None and kind in ("dc", "current"):
        raise SystemExit("--mesh belongs to `irona sim thermal` and `irona sim emi`")

    def engine():
        if args.quick:
            return commands.run_quick(project)
        if kind == "dc":
            return commands.run_dc(project)
        if kind == "current":
            from irona.sim import current

            return current.run(project)
        if kind == "emi":
            from irona.sim import emi

            return emi.run_emi(project, 0.5 if args.mesh is None else args.mesh)
        return commands.run_thermal(project, 0.5 if args.mesh is None else args.mesh)

    return contract.run(f"sim {kind}", project, engine, args.out)


def cmd_check(args) -> int:
    from irona.drc import DRCEngine
    from irona.erc import ERCEngine

    pr = Project(args.project)
    result = {
        "drc": DRCEngine(pr.pcb).run_drc() if pr.pcb else None,
        "erc": ERCEngine(pr.sch, pr.circuit).run_erc() if pr.sch else None,
    }
    print(json.dumps(result, indent=2))
    failed = any(r and r.get("error_count", 0) for r in result.values())
    return 1 if args.check and failed else 0


def _packs_of(folder) -> list:
    """Pack ids for a result file; empty when the folder or its rules/project.toml can't be read."""
    from irona import rules
    try:
        return rules.load(Path(folder)).pack_ids if Path(folder).is_dir() else []
    except rules.PackError:
        return []


def _open_project(folder: Path) -> Project:
    from irona.contract import MissingInput
    if not Path(folder).is_dir():
        raise MissingInput(f"Project folder not found: {folder}")
    return Project(folder)


def _require(path, what: str, folder) -> Path:
    from irona.contract import MissingInput
    if not path:
        raise MissingInput(f"No {what} in {folder}")
    return path


def cmd_drc(args) -> int:
    from irona import contract
    from irona.drc import DRCEngine

    def engine():
        from irona.rules import PackError
        pr = _open_project(args.project)
        if args.kicad:
            return _kicad_drc(pr)
        try:
            report = DRCEngine(_require(pr.pcb, ".kicad_pcb", pr.dir), min_clearance_mm=args.clearance,
                               min_drill_mm=args.drill).run_drc()
        except PackError as e:
            raise contract.MissingInput(str(e))
        findings = [contract.finding(v.get("item", ""), v["rule"], contract.bucket_for(v["severity"]), v["description"],
                                     at=v.get("location")) for v in report["violations"]]
        return findings, {k: v for k, v in report.items() if k != "violations"}

    return contract.run("drc", args.project, engine, args.out, packs=_packs_of(args.project))


def cmd_facts_get(args) -> int:
    from irona import contract, facts

    try:
        print(json.dumps(facts.get(args.mpn, args.project, args.field), indent=2, default=str))
    except contract.MissingInput as e:
        print(json.dumps(contract.finding("", "MISSING_INPUT", "needs_a_look", str(e))))
        return contract.EXIT_MISSING
    return 0


def cmd_facts_check(args) -> int:
    from irona import contract, facts

    return contract.run("facts", args.project, lambda: (facts.check(args.project), {}), args.out)


def cmd_parts(args) -> int:
    from irona import contract, parts, suppliers

    try:
        if args.action == "update":
            out = parts.update(args.url)
        elif args.action == "datasheet":
            out = {"file": str(parts.datasheet(args.number))}
        elif args.action == "get":
            out = {"parts": parts.get(args.number), "library_age_days": parts.age_days()}
            if args.online:
                out["online"] = suppliers.search(args.number)
        else:
            found = parts.search(args.words, args.package, args.min_stock, args.basic,
                                 dict(a.partition("=")[::2] for a in args.attr or []), args.limit)
            out = {"parts": found, "library_age_days": parts.age_days()}
    except contract.MissingInput as e:
        print(json.dumps(contract.finding("", "MISSING_INPUT", "needs_a_look", str(e))))
        return contract.EXIT_MISSING
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_ato(args) -> int:
    from irona import atopile, contract

    return contract.run("ato", args.board if args.board.is_dir() else args.source, lambda: atopile.take(
        args.source, args.board, args.build, not args.no_build, args.force, args.dry_run), args.out)


def cmd_routable(args) -> int:
    from irona import contract, routability

    def engine():
        pr = _open_project(args.project)
        return routability.check(_require(pr.pcb, ".kicad_pcb", pr.dir)), {}

    return contract.run("routable", args.project, engine, args.out, packs=_packs_of(args.project))


def _kicad_drc(pr):
    """KiCad's DRC, plus a finding when the generated rules file is missing or out of date."""
    from irona import contract, kicad_cli, rules
    from irona.board import Board
    from irona.rules import kicad_files

    pcb = _require(pr.pcb, ".kicad_pcb", pr.dir)
    findings, data = kicad_cli.drc(pcb)
    try:
        rs = rules.load(pr.dir, layers=len(Board(pcb).copper_layers))
        stale = [f for f in kicad_files.check(pr.dir, rs)
                 if f["code"] in ("RULES_NOT_BUILT", "RULES_STALE", "NO_PROJECT_FILE")]
        for f in stale:
            f["message"] = "KiCad checked without Irona's current rules: " + f["message"]
        findings = stale + findings
        data["packs"] = rs.pack_ids
    except rules.PackError as e:
        findings.insert(0, contract.finding("", "RULES_UNREADABLE", "needs_a_look", str(e)))
    return findings, data


def cmd_erc(args) -> int:
    from irona import contract
    from irona.erc import ERCEngine

    def engine():
        pr = _open_project(args.project)
        if args.kicad:
            from irona import kicad_cli
            return kicad_cli.erc(_require(pr.sch, ".kicad_sch", pr.dir))
        report = ERCEngine(_require(pr.sch, ".kicad_sch", pr.dir), pr.circuit).run_erc()
        findings = [contract.finding(v.get("item", ""), v["rule"], contract.bucket_for(v["severity"]), v["description"])
                    for v in report["violations"] + report["warnings"]]
        return findings, {k: v for k, v in report.items() if k not in ("violations", "warnings")}

    return contract.run("erc", args.project, engine, args.out)


def cmd_rules(args) -> int:
    from irona import contract, rules
    from irona.rules import kicad_files

    if args.action == "list":
        for pack_id, path in sorted(rules.available_packs(args.project if args.project and args.project.is_dir() else None).items()):
            p = rules.load_pack(pack_id, args.project if args.project and args.project.is_dir() else None)
            flag = "" if p.get("verified", True) else "  (unverified)"
            print(f"{pack_id}@{p['version']}  {p['kind']:<9}  {p['name']}{flag}")
        return 0

    def engine():
        pr = _open_project(args.project)
        board = None
        if pr.pcb:
            from irona.board import Board
            board = Board(pr.pcb)
        try:
            rs = rules.load(pr.dir, layers=len(board.copper_layers) if board else 2)
        except rules.PackError as e:
            raise contract.MissingInput(str(e))
        if args.action == "build":
            info = kicad_files.build(pr.dir, rs, dry=args.dry_run)
            findings = [contract.finding(Path(info["dru"]).name, "RULES_WRITTEN", "suggested",
                                         f"{'Would write' if args.dry_run else 'Wrote'} {info['rules']} rules from "
                                         f"{', '.join(rs.pack_ids)}.")]
            findings += [contract.finding(Path(info["pro"]).name, "PROJECT_TIGHTENED", "suggested",
                                          f"{c['where']}: {c['from']} -> {c['to']} mm") for c in info["pro_changes"]]
            if not info["pro"]:
                findings.append(contract.finding("", "NO_PROJECT_FILE", "suggested",
                                                 "No .kicad_pro: only the .kicad_dru was written. KiCad applies it once "
                                                 "the board is opened as part of a project."))
            return findings, {"rules": rs.summary(), **info}
        return kicad_files.check(pr.dir, rs, board), {"rules": rs.summary()}

    code = contract.run(f"rules {args.action}", args.project, engine, args.out, packs=_packs_of(args.project))
    return code


def cmd_circuit(args) -> int:
    """irona circuit export: write circuit.json from KiCad's netlist of the schematic."""
    from irona import circuit, contract

    def engine():
        pr = _open_project(args.project)
        sch = _require(pr.sch, ".kicad_sch", pr.dir)
        data = circuit.export(sch)
        problems = circuit.check(data)
        target = pr.dir / circuit.CIRCUIT_FILE
        findings = [contract.finding(sch.name, "CIRCUIT_UNUSABLE", "your_call", p) for p in problems]
        if problems and not args.force:
            findings.append(contract.finding(circuit.CIRCUIT_FILE, "CIRCUIT_NOT_WRITTEN", "your_call",
                                             "circuit.json was not written; fix the schematic or pass --force."))
        elif not args.dry_run:
            circuit.write(data, target)
            findings.append(contract.finding(circuit.CIRCUIT_FILE, "CIRCUIT_WRITTEN", "suggested",
                                             f"Wrote {len(data['components'])} parts, {len(data['nets'])} nets, "
                                             f"{len(data['power_flags'])} power-flagged net(s)."))
        legacy = sorted(pr.dir.glob("*_netlist.json"))
        if legacy:
            findings.append(contract.finding(legacy[0].name, "LEGACY_NETLIST", "suggested",
                                             f"{legacy[0].name} is no longer read once circuit.json exists; delete it."))
        return findings, {"path": str(target), "components": len(data["components"]), "nets": len(data["nets"]),
                          "power_flags": data["power_flags"], "sheets_with_notes": sorted(data["notes"])}

    return contract.run(f"circuit {args.action}", args.project, engine, args.out)


def cmd_sch(args) -> int:
    """irona sch build: write the KiCad schematic from circuit.toml."""
    from irona import contract
    from irona.schgen.build import build

    def engine():
        return build(args.project, args.model, args.force, args.dry_run)

    return contract.run(f"sch {args.action}", args.project, engine, args.out)


def cmd_board(args) -> int:
    """irona board init / irona place."""
    from irona import contract
    from irona.layout import commands

    run = commands.board_init if args.command == "board" else commands.place_board
    name = "board init" if args.command == "board" else "place"

    def engine():
        return run(args.project, args.force, args.dry_run)

    return contract.run(name, args.project, engine, args.out)


def cmd_bench(args) -> int:
    from irona.bench import commands
    return commands.main(args)


def cmd_route(args) -> int:
    """irona route critical / auto / install."""
    from irona import contract
    from irona.route import commands

    if args.route_command == "install":
        return contract.run("route install", ".", lambda: commands.install(args.orthoroute), args.out)

    def engine():
        if args.route_command == "critical":
            return commands.route_critical(args.project, args.force, args.dry_run)
        if args.route_command == "pours":
            from irona.route import pours

            return pours.add(args.project, args.dry_run, args.min_width)
        return commands.route_auto(args.project, args.router, args.force, args.dry_run)

    return contract.run(f"route {args.route_command}", args.project, engine, args.out)


def cmd_search(args) -> int:
    """irona search: many placements, each routed and scored."""
    from irona import contract
    from irona.layout import explore

    def engine():
        return explore.run(args.project, args.candidates, args.pool, args.keep, args.jobs, args.seed, args.steps,
                           args.dir, args.shrink, args.max_rise)

    return contract.run("search", args.project, engine, args.out)


def cmd_build(args) -> int:
    """irona build: circuit to factory files in one command."""
    import os

    from irona import build, contract

    if not os.environ.get(build.WORKER):
        return build.supervise(args.argv, args.project, args.progress, args.out)

    def engine():
        return build.build(args.project, args.candidates, args.jobs, args.seed, args.steps, args.fresh, args.progress)

    return contract.run("build", args.project, engine, args.out, packs=_packs_of(args.project))


def cmd_versions(args) -> int:
    from irona.contract import tool_versions
    print(json.dumps(tool_versions(), indent=2))
    return 0


def cmd_sch_edit(args) -> int:
    from irona import contract, schedit

    op = {k: v for k, v in vars(args).items() if k in ("ref", "text", "name", "net", "value", "footprint", "sheet", "symbol")}
    op["op"] = args.edit
    if args.edit == "connect":
        op["pin"] = args.pin
    if args.edit == "add-part":
        pairs = [p.split("=", 1) for p in args.pin]
        bad = [p for p, pair in zip(args.pin, pairs) if len(pair) != 2 or [q[0] for q in pairs].count(pair[0]) > 1]
        if bad:
            refusal = contract.finding(args.ref, "SCH_BAD_PIN", "your_call",
                                       f"--pin is PIN=NET, once per pin: {', '.join(bad)}")
            return contract.run("sch edit", args.project, lambda: ([refusal], {"written": False}), args.out)
        op["pins"] = dict(pairs)
    return contract.run("sch edit", args.project, lambda: schedit.edit(args.project, op, args.dry_run), args.out)


def cmd_sch_sync(args) -> int:
    from irona import contract, schedit

    return contract.run("sch sync", args.project,
                        lambda: schedit.sync(args.project, args.model, args.dry_run), args.out)


def cmd_bom(args) -> int:
    from irona import bom, contract

    return contract.run("bom", args.project, lambda: bom.build(args.project, args.fab, args.dry_run), args.out)


def cmd_spice(args) -> int:
    from irona import contract, spice

    return contract.run("spice", args.project, lambda: spice.run(args.project), args.out)


def cmd_review(args) -> int:
    if args.summary or args.check:
        from irona import contract, review_parts

        try:
            out = review_parts.summary(args.project) if args.summary else review_parts.check(args.project, args.check, args.stage)
        except (contract.MissingInput, FileNotFoundError) as e:
            print(json.dumps(contract.finding("", "MISSING_INPUT", "needs_a_look", str(e))))
            return contract.EXIT_MISSING
        print(json.dumps(out, indent=2, default=str))
        return 0
    from irona.sipi_review import SIPIReviewer
    from irona.circuit_review import CircuitReviewer

    pr = Project(args.project)
    result = {
        "sipi": SIPIReviewer(pr.pcb, pr.sch, pr.circuit, pr.load_sim_inputs()).generate_review_report(args.stage) if pr.pcb else None,
        "circuit": CircuitReviewer().run_full_analysis(pr.sch, pr.pcb, pr.output_dir / "circuit-review", args.stage)
                   if pr.sch and pr.pcb else None,
    }
    if result["sipi"] or result["circuit"]:
        from irona.suppress import Suppressions

        used = {i for part in (result["sipi"], result["circuit"]) if part for i in part.pop("suppressions_used")}
        if result["circuit"]:
            del result["circuit"]["suppressions"]
        result["suppressions"] = Suppressions(Path(args.project)).report(used)
    print(json.dumps(result, indent=2, default=str))
    return 0


def cmd_docs(args) -> int:
    from irona.docs import DocumentationGenerator

    out = DocumentationGenerator(args.project, Path(args.out) if args.out else None).build_all()
    print(json.dumps(out, indent=2, default=str))
    return 1 if args.check and (out["failed"] or out["missing"]) else 0


def cmd_mcp(args) -> int:
    from irona.mcp_server import main as serve
    return serve(str(args.project) if args.project else None)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="irona", description="Simulation, checks, review and documentation for KiCad projects.")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sim", help="`sim dc|thermal|emi PROJECT` runs SimCraft and `sim current PROJECT` checks copper widths "
                                   "(inputs: sim.toml); `sim PROJECT` gives the quick DC, thermal and impedance estimates")
    p.add_argument("target", nargs="+", metavar="[dc|thermal|emi|current] PROJECT")
    p.add_argument("--current", action="append", metavar="NET=AMPS", help="load current on a net (repeatable)")
    p.add_argument("--power", action="append", metavar="REF=WATTS", help="power dissipated by a part (repeatable)")
    p.add_argument("--ambient", type=float, help="ambient temperature, °C (default 25)")
    p.add_argument("--save", action="store_true", help="remember these inputs for the report / plugins")
    p.add_argument("--check", action="store_true", help="exit 1 if any limit is exceeded")
    p.add_argument("--quick", action="store_true", help="thermal: the lumped estimate instead of SimCraft")
    p.add_argument("--mesh", type=float, help="thermal: element size, mm (default 0.5)")
    p.add_argument("--out", help="dc, thermal, emi, current: write a result file (JSON) here")
    p.set_defaults(func=cmd_sim)

    p = sub.add_parser("search", help="try many placements, route each and rank them; the board is not changed")
    p.add_argument("project", type=Path)
    p.add_argument("--candidates", type=int, default=40, help="layouts to route (default 40)")
    p.add_argument("--pool", type=int, default=0, help="placements to search (default 4 x candidates, 16 x with a converter)")
    p.add_argument("--keep", type=int, default=5, help="layouts to list in the report (default 5)")
    p.add_argument("--jobs", type=int, default=0, help="parallel workers (default: one per processor)")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--steps", type=int, default=6000, help="moves tried per placement (default 6000)")
    p.add_argument("--shrink", action="store_true",
                   help="first find the smallest outline that still routes, then search on that")
    p.add_argument("--max-rise", type=float, default=40.0,
                   help="--shrink: rough warming above the air not to exceed, from sim.toml's part powers (default 40 °C)")
    p.add_argument("--dir", type=Path, help="output folder (default PROJECT/irona-out/layout-search)")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("build", help="circuit to factory files: schematic, board, layout search, KiCad's checks, "
                                     "simulation; the project changes only if the board passes")
    p.add_argument("project", type=Path)
    p.add_argument("--candidates", type=int, default=15, help="layouts to route (default 15)")
    p.add_argument("--jobs", type=int, default=0, help="parallel workers (default: one per processor)")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--steps", type=int, default=6000, help="moves tried per placement (default 6000)")
    p.add_argument("--fresh", action="store_true",
                   help="draw the schematic and board again from the input files instead of keeping those there")
    p.add_argument("--progress", type=Path, help="progress file (default PROJECT/irona-out/build/progress.json)")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("check", help="DRC + ERC")
    p.add_argument("project", type=Path)
    p.add_argument("--check", action="store_true", help="exit 1 on any error")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("drc", help="design-rule check, one JSON finding per line (exit 0 ran, 1 crashed, 10 missing input)")
    p.add_argument("project", type=Path)
    p.add_argument("--clearance", type=float, help="override the packs' minimum copper clearance, mm")
    p.add_argument("--drill", type=float, help="override the packs' minimum via drill, mm")
    p.add_argument("--kicad", action="store_true", help="run KiCad's own DRC (kicad-cli) against the generated rules")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_drc)

    p = sub.add_parser("routable", help="can the placed board be routed at all? rule areas, closed-in pads, narrow gaps "
                                        "(exit 0 ran, 1 crashed, 10 missing input)")
    p.add_argument("project", type=Path)
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_routable)

    p = sub.add_parser("facts", help="datasheet facts per part number, each with its file, revision and page")
    facts_sub = p.add_subparsers(dest="facts_command", required=True)
    f = facts_sub.add_parser("get", help="print what is stored for a part number (JSON)")
    f.add_argument("mpn")
    f.add_argument("field", nargs="?", help='one fact, or "pins"')
    f.add_argument("--project", type=Path, default=Path("."), help="where to look for facts/ (default: here)")
    f.set_defaults(func=cmd_facts_get)
    f = facts_sub.add_parser("check", help="compare the schematic's symbols with the stored pin tables")
    f.add_argument("project", type=Path)
    f.add_argument("--out", help="write a result file (JSON) here")
    f.set_defaults(func=cmd_facts_check)

    p = sub.add_parser("parts", help="the local JLCPCB/LCSC parts library, with datasheet links")
    parts_sub = p.add_subparsers(dest="action", required=True)
    a = parts_sub.add_parser("update", help="make a database the parts library")
    a.add_argument("--url", required=True, help="a jlcparts-format SQLite file (a URL, file:// included)")
    a = parts_sub.add_parser("search", help="find parts that match every word")
    a.add_argument("words", nargs="*")
    a.add_argument("--package", help="exact package, e.g. 0603 or LQFP-48")
    a.add_argument("--min-stock", type=int, default=0)
    a.add_argument("--basic", action="store_true", help="only JLCPCB basic parts (no feeder fee)")
    a.add_argument("--attr", action="append", metavar="NAME=TEXT", help="attribute contains TEXT (repeatable)")
    a.add_argument("--limit", type=int, default=20)
    a = parts_sub.add_parser("get", help="one part by LCSC number (C12345) or manufacturer part number")
    a.add_argument("number")
    a.add_argument("--online", action="store_true", help="also ask DigiKey and Mouser (needs your API keys)")
    a = parts_sub.add_parser("datasheet", help="save one part's datasheet PDF")
    a.add_argument("number")
    p.set_defaults(func=cmd_parts)

    p = sub.add_parser("ato", help="build an atopile project and write its circuit.json into a board folder")
    p.add_argument("source", type=Path, help="the atopile project (the folder with ato.yaml)")
    p.add_argument("board", type=Path, help="the KiCad project folder to write into")
    p.add_argument("--build", default="default", help="which build in ato.yaml (default: default)")
    p.add_argument("--no-build", action="store_true", help="take the last build as it is")
    p.add_argument("--force", action="store_true", help="replace a circuit.json that did not come from atopile")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--out", help="write the result file here")
    p.set_defaults(func=cmd_ato)

    p = sub.add_parser("erc", help="electrical-rule check, one JSON finding per line (exit 0 ran, 1 crashed, 10 missing input)")
    p.add_argument("project", type=Path)
    p.add_argument("--kicad", action="store_true", help="run KiCad's own ERC (kicad-cli) on every sheet")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_erc)

    p = sub.add_parser("rules", help="rule packs: build writes .kicad_dru and tightens .kicad_pro; check compares "
                                     "them and the board stack-up with the packs; list shows the packs")
    p.add_argument("action", choices=["build", "check", "list"])
    p.add_argument("project", type=Path, nargs="?")
    p.add_argument("--dry-run", action="store_true", help="build: show what would be written")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("circuit", help="export writes circuit.json (parts, nets, power flags, sheet notes) from "
                                       "KiCad's netlist of the schematic")
    p.add_argument("action", choices=["export"])
    p.add_argument("project", type=Path)
    p.add_argument("--dry-run", action="store_true", help="check the export without writing circuit.json")
    p.add_argument("--force", action="store_true", help="write circuit.json even when the export looks broken")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_circuit)

    p = sub.add_parser("sch", help="write the schematic from circuit.toml, edit it, or sync model changes into it")
    acts = p.add_subparsers(dest="action", required=True)

    def action(name, help_text, func=cmd_sch_edit, parent=acts):
        a = parent.add_parser(name, help=help_text)
        a.add_argument("project", help="project folder")
        a.add_argument("--dry-run", action="store_true", help="build and check, but write nothing into the project")
        a.add_argument("--out", help="write the result file here")
        a.set_defaults(func=func)
        return a

    a = action("build", "write the KiCad schematic from circuit.toml", cmd_sch)
    a.add_argument("--model", help="circuit model (default: <project>/circuit.toml)")
    a.add_argument("--force", action="store_true", help="replace an existing schematic (a copy is kept)")
    a = action("sync", "carry circuit.toml changes into the existing schematic", cmd_sch_sync)
    a.add_argument("--model", help="circuit model (default: <project>/circuit.toml)")

    e = acts.add_parser("edit", help="one small change to the existing schematic")
    e.add_argument("project", help="project folder")
    edits = e.add_subparsers(dest="edit", required=True)

    def change(name, help_text, *words):
        a = edits.add_parser(name, help=help_text)
        for w in words:
            a.add_argument(w.lower(), metavar=w)
        a.add_argument("--dry-run", action="store_true", help="check the change, but write nothing")
        a.add_argument("--out", help="write the result file here")
        a.set_defaults(func=cmd_sch_edit)
        return a

    change("set-value", "change a part's value", "REF", "TEXT")
    change("set-footprint", "change a part's footprint", "REF", "TEXT")
    change("set-field", "set a symbol field such as MPN or LCSC", "REF", "NAME", "TEXT")
    change("connect", "move one unwired pin to a net (NC for unused)", "REF", "PIN", "NET")
    a = change("add-part", "add a part with a label on each pin", "REF", "SYMBOL")
    a.add_argument("--value")
    a.add_argument("--footprint")
    a.add_argument("--sheet", help="sheet name (default: the root sheet)")
    a.add_argument("--pin", action="append", default=[], metavar="PIN=NET", required=True)

    p = sub.add_parser("board", help="init makes a new board from circuit.json and board.toml")
    p.add_argument("action", choices=["init"])
    p.add_argument("project", help="project folder")
    p.add_argument("--dry-run", action="store_true", help="build and check, but write nothing into the project")
    p.add_argument("--force", action="store_true", help="replace an existing board (a copy is kept)")
    p.add_argument("--out", help="write the result file here")
    p.set_defaults(func=cmd_board)

    p = sub.add_parser("place", help="place the board's parts (placement.toml)")
    p.add_argument("project", help="project folder")
    p.add_argument("--dry-run", action="store_true", help="report positions without moving anything")
    p.add_argument("--force", action="store_true", help="place even though the board has tracks (a copy is kept)")
    p.add_argument("--out", help="write the result file here")
    p.set_defaults(func=cmd_board)

    p = sub.add_parser("route", help="route the board")
    routes = p.add_subparsers(dest="route_command", required=True)
    for name, text in (("critical", "route and lock the critical nets (KiCadRoutingTools)"),
                       ("auto", "route the rest (Freerouting, or OrthoRoute first on large boards)")):
        r = routes.add_parser(name, help=text)
        r.add_argument("project", help="project folder")
        r.add_argument("--dry-run", action="store_true", help="route and report without writing the board")
        r.add_argument("--force", action="store_true", help="replace existing tracks (a copy is kept)")
        r.add_argument("--out", help="write the result file here")
        if name == "auto":
            r.add_argument("--router", choices=("auto", "freerouting", "orthoroute"), default="auto")
        r.set_defaults(func=cmd_route)
    r = routes.add_parser("pours", help="add copper pours for the heavy current paths of sim.toml (before routing)")
    r.add_argument("project", help="project folder")
    r.add_argument("--dry-run", action="store_true", help="report without writing the board")
    r.add_argument("--min-width", type=float, default=1.0, metavar="MM",
                   help="pour only where a path needs more than this (default 1.0 mm)")
    r.add_argument("--out", help="write the result file here")
    r.set_defaults(func=cmd_route)
    r = routes.add_parser("install", help="download the pinned routers")
    r.add_argument("--orthoroute", action="store_true", help="also OrthoRoute and its GPU libraries")
    r.add_argument("--out", help="write the result file here")
    r.set_defaults(func=cmd_route)

    p = sub.add_parser("bench", help="score routed boards, or route and score the PCBWorld benchmark boards")
    bench = p.add_subparsers(dest="bench_command", required=True)
    b = bench.add_parser("score", help="score one routed board (needs its .kicad_pro beside it)")
    b.add_argument("board", help="routed .kicad_pcb")
    before = b.add_mutually_exclusive_group(required=True)
    before.add_argument("--bare", help="the same board with no tracks or vias")
    before.add_argument("--open-before", type=int, help="open connections on the bare board")
    b = bench.add_parser("run", help="route benchmark boards with Freerouting and score them")
    b.add_argument("corpus", help="PCBWorld boards or a pcb-corpus clone (tools/bench/README.md)")
    b.add_argument("--jar", required=True, help="Freerouting jar (the paper uses 2.1.0)")
    b.add_argument("--out", required=True, help="write results here (JSON)")
    b.add_argument("--tier", choices=("A", "B", "C"))
    b.add_argument("--family", choices=("motor", "power", "mcu"))
    b.add_argument("--names", nargs="+", help="only these boards")
    b.add_argument("--limit", type=int)
    b.add_argument("--runs", type=int, default=5)
    b.add_argument("--keep", help="folder for each board's best routed result")
    b.add_argument("--ground-vias", action="store_true", help="via each pad of a poured net before routing")
    b.add_argument("--jobs", type=int, default=1, help="boards routed at once (timings suffer above 1)")
    b.add_argument("--timeout", type=int, default=1800, help="seconds per run")
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("versions", help="versions of KiCad, KiBot, SimCraft, ngspice, Java, Freerouting and Irona")
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("review", help="SI/PI + circuit review")
    p.add_argument("project", type=Path)
    only = p.add_mutually_exclusive_group()
    only.add_argument("--summary", action="store_true", help="what the board is, in a few lines")
    only.add_argument("--check", choices=CHECKS, help="run one check on its own")
    p.add_argument("--stage", choices=("unplaced", "placed", "routed"),
                   help="how far along the board is (default: read from the board)")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("bom", help="bill of materials in the chosen fab's columns")
    p.add_argument("project", type=Path)
    p.add_argument("--fab", choices=("auto", "jlcpcb", "pcbway", "generic"), default="auto",
                   help="column layout (auto: from the project's fab rule pack)")
    p.add_argument("--dry-run", action="store_true", help="report without writing the file")
    p.add_argument("--out", help="write the result file here")
    p.set_defaults(func=cmd_bom)

    p = sub.add_parser("spice", help="simulate the schematic's subcircuits in ngspice")
    p.add_argument("project", type=Path)
    p.add_argument("--out", help="write the result file here")
    p.set_defaults(func=cmd_spice)

    p = sub.add_parser("docs", help="report, schematic PDF, Gerbers, BOM and fab package")
    p.add_argument("project", type=Path)
    p.add_argument("--out", help="output folder (default PROJECT/irona-out/docs)")
    p.add_argument("--check", action="store_true", help="exit 1 if KiBot failed")
    p.set_defaults(func=cmd_docs)


    p = sub.add_parser("mcp", help="MCP server (stdio) for Claude Code, Claude Desktop and Antigravity")
    p.add_argument("--project", type=Path, help="default project; tools also accept a `project` argument")
    p.set_defaults(func=cmd_mcp)

    args, extra = parser.parse_known_args(argv)
    args.argv = list(sys.argv[1:] if argv is None else argv)
    if extra:  # argparse stops reading positionals at an option: `sim thermal --quick PROJECT`
        if args.command != "sim" or any(x.startswith("-") for x in extra):
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
        args.target += extra
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
