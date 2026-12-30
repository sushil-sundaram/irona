#!/usr/bin/env python3
"""The driver (0.5 mm pitch) and microcontroller route badly with the default 0.25 mm track.
Run after `irona board init`: sets the Default net class to 0.2 / 0.2 mm with 0.6 / 0.3 mm vias."""
import json
from pathlib import Path

pro = Path(__file__).with_name("bldc_48v_10a.kicad_pro")
data = json.loads(pro.read_text(encoding="utf-8"))
for cls in data["net_settings"]["classes"]:
    if cls["name"] == "Default":
        cls.update(clearance=0.2, track_width=0.2, via_diameter=0.6, via_drill=0.3)
pro.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
