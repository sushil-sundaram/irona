"""Review findings set aside in `.kicad-happy.json` ("suppressions"), with a reason that stays visible.

    {"suppressions": [{"rule_id": "VM-001", "nets": ["LED_DATA"], "reason": "U3 shifts it"}]}

`components` and `nets` (globs) narrow an entry; an entry without a reason is ignored.
"""

import re
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Dict, List, Tuple

_SCRIPTS = str(Path(__file__).resolve().parent / "happy")


def _load(project_dir: Path) -> List[Dict[str, Any]]:
    if _SCRIPTS not in sys.path:
        sys.path.insert(0, _SCRIPTS)
    from project_config import load_config  # vendored kicad-happy

    return list(load_config(str(project_dir)).get("suppressions", []))


def _matches(entry: Dict[str, Any], rule_id: str, components, nets) -> bool:
    if entry.get("rule_id") != rule_id:
        return False
    for wanted, have in ((entry.get("components"), components), (entry.get("nets"), nets)):
        if not wanted:
            continue
        names = {n for h in have or [] for n in (str(h), str(h).lstrip("/"), str(h).rsplit("/", 1)[-1])}
        if not any(fnmatch(n, str(p)) or fnmatch(n, str(p).lstrip("/")) for n in names for p in wanted):
            return False
    return True


class Suppressions:
    def __init__(self, project_dir: Path):
        found = _load(project_dir)
        self.entries = [e for e in found if str(e.get("reason") or "").strip()]
        self.ignored = [e for e in found if not str(e.get("reason") or "").strip()]
        self.used: set = set()

    def reason(self, rule_id: str, components=None, nets=None) -> str:
        """The reason of the first entry that covers this finding; "" when none does."""
        hit = ""
        for i, entry in enumerate(self.entries):
            if _matches(entry, rule_id, components, nets):
                self.used.add(i)
                hit = hit or str(entry["reason"])
        return hit

    def apply(self, findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Marks each finding `suppressed` with its `suppression_reason`; nothing is removed."""
        for f in findings:
            why = self.reason(f.get("rule_id", ""), f.get("components"), f.get("nets"))
            f["suppressed"], f["suppression_reason"] = bool(why), why
        return findings

    def split_lines(self, categories: List[Dict[str, Any]]) -> Tuple[List[str], List[Dict[str, str]]]:
        """SI/PI results are sentences: (those still standing, those set aside), and each category keeps only its
        standing ones. Passes are never set aside."""
        kept, aside = [], []
        for category in categories:
            standing = []
            for line in category["findings"]:
                words = [w.strip(".:'\"") for w in re.findall(r"[^\s,()]+", line)]
                why = "" if line.startswith("✅") else self.reason(category.get("rule_id", ""), words, words)
                if why:
                    aside.append({"rule_id": category["rule_id"], "finding": line, "reason": why})
                else:
                    standing.append(line)
            category["findings"] = standing
            kept += standing
        return kept, aside

    def report(self, used: set = None) -> Dict[str, List[Dict[str, Any]]]:
        """Entries to clean up. `used`: indices matched elsewhere in the same review."""
        hit = self.used | (used or set())
        return {"matches_nothing": [e for i, e in enumerate(self.entries) if i not in hit],
                "ignored_no_reason": self.ignored}
