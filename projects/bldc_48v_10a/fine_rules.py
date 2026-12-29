#!/usr/bin/env python3
"""The driver (0.5 mm pitch) and microcontroller do not route with the default 0.25 mm track and 0.2 mm gap.
Run after `irona board init`: sets the Default net class to 0.2 / 0.15 mm with 0.5 / 0.3 mm vias."""
import json
from pathlib import Path

pro = Path(__file__).with_name("bldc_48v_10a.kicad_pro")
data = json.loads(pro.read_text(encoding="utf-8"))
for cls in data["net_settings"]["classes"]:
    if cls["name"] == "Default":
        cls.update(clearance=0.15, track_width=0.2, via_diameter=0.5, via_drill=0.3)
pro.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
