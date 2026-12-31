#!/usr/bin/env python3
"""Builds, places and routes the board from scratch, then adds the power copper. Run with KiCad's Python after
`irona route install`, from the repository root: python3 projects/bldc_48v_10a/route_board.py OUTPUT_FOLDER"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from irona.layout.explore import _ground_vias, _solid_starved  # noqa: E402
from irona.route import commands as route  # noqa: E402

# The 48 V copper that carries the current is on F.Cu, so signals may use In2.Cu too: with only the two outer
# layers the gate driver's pins cannot all be reached. In1.Cu stays a whole ground plane.
_keep_planes = route.keep_planes
route.keep_planes = lambda dsn: re.sub(r'(\(layer\s+"?In2\.Cu"?\s*\(type\s+)power\)', r"\1signal)", _keep_planes(dsn))

out = Path(sys.argv[1]).resolve()
shutil.rmtree(out, ignore_errors=True)
shutil.copytree(HERE, out, ignore=shutil.ignore_patterns("irona-out", "__pycache__"))


def irona(*args):
    subprocess.run([sys.executable, "-m", "irona", *args], cwd=HERE.parents[1], check=False)


irona("board", "init", str(out), "--force")
subprocess.run([sys.executable, str(out / "fine_rules.py")], check=True)
irona("rules", "build", str(out))
irona("place", str(out), "--force")
pcb = next(out.glob("*.kicad_pcb"))
pro = pcb.with_suffix(".kicad_pro")
rules = pro.read_text(encoding="utf-8")  # saving from pcbnew rewrites the project file


def copper(script, *args):
    subprocess.run([sys.executable, str(script), str(pcb), *args], check=True)
    pro.write_text(rules, encoding="utf-8")


# the power copper goes in first, then the routers are kept off it
copper(out / "power_copper.py")
copper(out / "power_copper.py", "--keepouts")
copper(out / "fanout.py")
for name, step in (("ground vias", lambda: _ground_vias(out, {"GND", "VBUS"})),
                   ("route critical", lambda: route.route_critical(out, keep_locked=True)),
                   ("route auto", lambda: route.route_auto(out, "freerouting", passes=25))):
    findings, info = step()
    print(name, {k: v for k, v in info.items() if k != "widths_mm"}, flush=True)
    print(sorted({f["code"] for f in findings}), flush=True)
shutil.copy2(pcb, out / "routed-before-finish.kicad_pcb")
copper(HERE / "finish_routes.py")
copper(out / "power_copper.py", "--remove-keepouts")
print("solid pads", _solid_starved(out))
errors, unrouted = route.Job(out).check()
print("DRC errors", len(errors), "unrouted", sorted(unrouted))
for e in errors[:60]:
    print(e["code"], e["ref"][:160])
