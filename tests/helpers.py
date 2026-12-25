import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

SAMPLES = REPO / "projects"
SOURCE_SUFFIXES = (".kicad_pcb", ".kicad_sch", "circuit.json", "-lib-table")


def drop_symbol_drawings(sch: Path) -> None:
    """Empties a sheet's lib_symbols and removes the project's libraries: its parts then have no known pins."""
    text = sch.read_text()
    start = text.index("(lib_symbols")
    depth = 0
    for end in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[end], 0)
        if not depth:
            break
    sch.write_text(text[:start] + "(lib_symbols)" + text[end + 1:])
    for extra in ("sym-lib-table",):
        (sch.parent / extra).unlink(missing_ok=True)


class ProjectTestCase(unittest.TestCase):
    """Copies a sample project's source files into a temp dir (tests never write into the repo)."""

    sample = "buck_12v_3v3"

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="irona_test_")
        src = SAMPLES / self.sample
        self.project_dir = Path(self._tmp) / self.sample
        self.project_dir.mkdir()
        for f in src.iterdir():
            if f.is_file() and f.name.endswith(SOURCE_SUFFIXES):
                shutil.copy2(f, self.project_dir / f.name)
        if (src / "libraries").is_dir():  # project symbol/footprint libraries (pin names)
            shutil.copytree(src / "libraries", self.project_dir / "libraries")
        self.pcb = next(self.project_dir.glob("*.kicad_pcb"))
        self.sch = next(self.project_dir.glob("*.kicad_sch"))
        circuit = self.project_dir / "circuit.json"
        self.circuit = circuit if circuit.exists() else None

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)
