"""
Command line entry point (also used by CI):

    python -m irona sim    PROJECT [--current NET=AMPS ...] [--power REF=WATTS ...] [--check]
    python -m irona check  PROJECT [--check]          # DRC + ERC (one JSON report)
    python -m irona drc    PROJECT [--out FILE]       # DRC, contract format (one finding per line)
    python -m irona erc    PROJECT [--out FILE]       # ERC, contract format
    python -m irona versions                          # versions of KiCad, KiBot, SimCraft, ngspice, ...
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


def cmd_check(args) -> int:
    from irona.drc import DRCEngine
    from irona.erc import ERCEngine

    pr = Project(args.project)
    result = {
        "drc": DRCEngine(pr.pcb).run_drc() if pr.pcb else None,
        "erc": ERCEngine(pr.sch, pr.netlist).run_erc() if pr.sch else None,
    }
    print(json.dumps(result, indent=2))
    failed = any(r and r.get("error_count", 0) for r in result.values())
    return 1 if args.check and failed else 0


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
        pr = _open_project(args.project)
        report = DRCEngine(_require(pr.pcb, ".kicad_pcb", pr.dir), min_clearance_mm=args.clearance,
                           min_drill_mm=args.drill).run_drc()
        findings = [contract.finding(v.get("item", ""), v["rule"], contract.bucket_for(v["severity"]), v["description"],
                                     at=v.get("location")) for v in report["violations"]]
        return findings, {k: v for k, v in report.items() if k != "violations"}

    return contract.run("drc", args.project, engine, args.out)


def cmd_erc(args) -> int:
    from irona import contract
    from irona.erc import ERCEngine

    def engine():
        pr = _open_project(args.project)
        report = ERCEngine(_require(pr.sch, ".kicad_sch", pr.dir), pr.netlist).run_erc()
        findings = [contract.finding(v.get("item", ""), v["rule"], contract.bucket_for(v["severity"]), v["description"])
                    for v in report["violations"] + report["warnings"]]
        return findings, {k: v for k, v in report.items() if k not in ("violations", "warnings")}

    return contract.run("erc", args.project, engine, args.out)


def cmd_versions(args) -> int:
    from irona.contract import tool_versions
    print(json.dumps(tool_versions(), indent=2))
    return 0


def cmd_review(args) -> int:
    from irona.sipi_review import SIPIReviewer
    from irona.circuit_review import CircuitReviewer

    pr = Project(args.project)
    result = {
        "sipi": SIPIReviewer(pr.pcb, pr.sch, pr.netlist, pr.load_sim_inputs()).generate_review_report() if pr.pcb else None,
        "circuit": CircuitReviewer().run_full_analysis(pr.sch, pr.pcb, pr.output_dir / "circuit-review") if pr.sch and pr.pcb else None,
    }
    print(json.dumps(result, indent=2, default=str))
    return 0


def cmd_docs(args) -> int:
    from irona.docs import DocumentationGenerator

    out = DocumentationGenerator(args.project, Path(args.out) if args.out else None).build_all()
    print(json.dumps(out, indent=2, default=str))
    return 0


def cmd_mcp(args) -> int:
    from irona.mcp_server import main as serve
    return serve(str(args.project) if args.project else None)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="irona", description="Simulation, checks, review and documentation for KiCad projects.")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sim", help="DC IR drop, current density, thermal and impedance estimates")
    p.add_argument("project", type=Path)
    p.add_argument("--current", action="append", metavar="NET=AMPS", help="load current on a net (repeatable)")
    p.add_argument("--power", action="append", metavar="REF=WATTS", help="power dissipated by a part (repeatable)")
    p.add_argument("--ambient", type=float, default=25.0, help="ambient temperature, °C")
    p.add_argument("--save", action="store_true", help="remember these inputs for the report / plugins")
    p.add_argument("--check", action="store_true", help="exit 1 if any limit is exceeded")
    p.set_defaults(func=cmd_sim)

    p = sub.add_parser("check", help="DRC + ERC")
    p.add_argument("project", type=Path)
    p.add_argument("--check", action="store_true", help="exit 1 on any error")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("drc", help="design-rule check, one JSON finding per line (exit 0 ran, 1 crashed, 10 missing input)")
    p.add_argument("project", type=Path)
    p.add_argument("--clearance", type=float, default=0.2, help="minimum copper clearance, mm")
    p.add_argument("--drill", type=float, default=0.3, help="minimum via drill, mm")
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_drc)

    p = sub.add_parser("erc", help="electrical-rule check, one JSON finding per line (exit 0 ran, 1 crashed, 10 missing input)")
    p.add_argument("project", type=Path)
    p.add_argument("--out", help="write a result file (JSON) here")
    p.set_defaults(func=cmd_erc)

    p = sub.add_parser("versions", help="versions of KiCad, KiBot, SimCraft, ngspice, Java, Freerouting and Irona")
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("review", help="SI/PI + circuit review")
    p.add_argument("project", type=Path)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("docs", help="report, schematic PDF, Gerbers, BOM and fab package")
    p.add_argument("project", type=Path)
    p.add_argument("--out", help="output folder (default PROJECT/irona-out/docs)")
    p.set_defaults(func=cmd_docs)


    p = sub.add_parser("mcp", help="MCP server (stdio) for Claude Code, Claude Desktop and Antigravity")
    p.add_argument("--project", type=Path, help="default project; tools also accept a `project` argument")
    p.set_defaults(func=cmd_mcp)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
