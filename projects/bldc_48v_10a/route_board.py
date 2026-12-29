#!/usr/bin/env python3
"""Builds, places and routes the board from scratch, then adds the power copper. Run with KiCad's Python after
`irona route install`, from the repository root: python3 projects/bldc_48v_10a/route_board.py OUTPUT_FOLDER"""
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from irona.layout.explore import _ground_vias, _solid_starved  # noqa: E402
from irona.route import commands as route  # noqa: E402

out = Path(sys.argv[1]).resolve()
shutil.rmtree(out, ignore_errors=True)
shutil.copytree(HERE, out, ignore=shutil.ignore_patterns("irona-out", "__pycache__"))


def irona(*args):
    subprocess.run([sys.executable, "-m", "irona", *args], cwd=HERE.parents[1], check=False)


irona("board", "init", str(out), "--force")
subprocess.run([sys.executable, str(out / "fine_rules.py")], check=True)
irona("place", str(out), "--force")
planes = route.Job(out).zone_nets
for name, step in (("ground vias", lambda: _ground_vias(out, planes)),
                   ("route critical", lambda: route.route_critical(out, keep_locked=True)),
                   ("route auto", lambda: route.route_auto(out, "freerouting", passes=25))):
    findings, info = step()
    print(name, {k: v for k, v in info.items() if k != "widths_mm"}, flush=True)
    print(sorted({f["code"] for f in findings}), flush=True)
pcb = next(out.glob("*.kicad_pcb"))
shutil.copy2(pcb, out / "routed-before-power.kicad_pcb")
pro = pcb.with_suffix(".kicad_pro")
rules = pro.read_text(encoding="utf-8")  # saving from pcbnew rewrites the project file
for script in (HERE / "finish_routes.py", out / "power_copper.py"):
    subprocess.run([sys.executable, str(script), str(pcb)], check=True)
    pro.write_text(rules, encoding="utf-8")
print("solid pads", _solid_starved(out))
errors, unrouted = route.Job(out).check()
print("DRC errors", len(errors), "unrouted", sorted(unrouted))
for e in errors[:60]:
    print(e["code"], e["ref"][:160])
