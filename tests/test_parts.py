import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from irona import cli, contract, mcp_tools, parts

# The columns Irona reads from a jlcparts database (jlcparts/sourceDb.py, format source-db-v2).
SCHEMA = """
CREATE TABLE jlc_components (lcsc INTEGER PRIMARY KEY, category TEXT, subcategory TEXT, mfr TEXT, package TEXT,
  manufacturer TEXT, library_type TEXT, preferred INTEGER, description TEXT, datasheet TEXT, stock INTEGER,
  price TEXT, attributes TEXT);
CREATE TABLE lcsc_components (lcsc INTEGER PRIMARY KEY, manufacturer TEXT, attributes TEXT);
"""
ROWS = [
    (8734, "Embedded", "Microcontrollers", "STM32F103C8T6", "LQFP-48", "STMicroelectronics", "base", 0,
     "72MHz ARM Cortex-M3", "https://example.com/f103.pdf", 5000, "1-9:2.5,10-:2.0", "{}"),
    (529, "Embedded", "Microcontrollers", "STM32G431CBU6", "UFQFPN-48", "STMicroelectronics", "expand", 0,
     "170MHz Cortex-M4 motor control", "https://example.com/g431.pdf", 40, '[{"qFrom": 1, "qTo": null, "price": 3.1}]',
     '{"Core": "Cortex-M4", "CAN": "FDCAN"}'),
    (100, "Resistors", "Chip Resistor", "0603WAF1002T5E", "0603", "UNI-ROYAL", "base", 0,
     "10kΩ 1% resistor", "", 0, "", '{"Resistance": "10kΩ", "Tolerance": "±1%"}'),
]


def make_db(path: Path) -> Path:
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO jlc_components VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ROWS)
        db.execute("INSERT INTO lcsc_components VALUES (529, 'ST', '{\"Operating Voltage\": \"1.71V~3.6V\"}')")
    db.close()
    return path


class Library(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="irona_parts_"))
        self.env = mock.patch.dict(os.environ, {"IRONA_PARTS": str(self.tmp)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def install(self):
        make_db(parts.db_path())


class TestSearch(Library):
    def test_every_word_must_match_and_parts_in_stock_come_first_by_library_type(self):
        self.install()
        self.assertEqual([p["lcsc"] for p in parts.search(["stm32"])], ["C8734", "C529"])
        self.assertEqual([p["lcsc"] for p in parts.search(["stm32", "motor"])], ["C529"])

    def test_filters(self):
        self.install()
        self.assertEqual([p["mpn"] for p in parts.search([], package="0603")], ["0603WAF1002T5E"])
        self.assertEqual([p["lcsc"] for p in parts.search(["stm32"], min_stock=100)], ["C8734"])
        self.assertEqual([p["lcsc"] for p in parts.search(["stm32"], basic=True)], ["C8734"])
        self.assertEqual([p["lcsc"] for p in parts.search([], attrs={"resistance": "10k"})], ["C100"])
        self.assertEqual([p["lcsc"] for p in parts.search(["stm32"], attrs={"can": ""})], ["C529"])
        self.assertEqual(len(parts.search([], limit=2)), 2)

    def test_like_wildcards_are_literal(self):
        self.install()
        self.assertEqual([p["lcsc"] for p in parts.search(["1%"])], ["C100"])
        self.assertEqual(parts.search(["_"]), [])

    def test_no_library_says_how_to_get_one(self):
        with self.assertRaisesRegex(contract.MissingInput, "irona parts update"):
            parts.search(["stm32"])


class TestGet(Library):
    def test_by_lcsc_number_and_by_mpn(self):
        self.install()
        [part] = parts.get("C529")
        self.assertEqual(part["datasheet"], "https://example.com/g431.pdf")
        self.assertEqual(part["prices"], [{"qty": 1, "price": 3.1}])
        self.assertEqual(part["attributes"]["CAN"], "FDCAN")
        self.assertEqual(part["attributes"]["Operating Voltage"], "1.71V~3.6V")
        [part] = parts.get("stm32f103c8t6")
        self.assertEqual(part["prices"], [{"qty": 1, "price": 2.5}, {"qty": 10, "price": 2.0}])

    def test_unknown_part_is_empty(self):
        self.install()
        self.assertEqual(parts.get("NOPE"), [])


class TestUpdate(Library):
    def test_installs_a_database_from_a_url(self):
        source = make_db(self.tmp / "published.sqlite3")
        info = parts.update(source.as_uri())
        self.assertEqual(info["parts"], 3)
        self.assertEqual(len(parts.search([])), 3)

    def test_no_source_is_built_in(self):
        """The user declined the community database Irona used to download by default (2026-12-29)."""
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            cli.main(["parts", "update"])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_a_bad_download_keeps_the_old_library(self):
        self.install()
        bad = self.tmp / "bad.sqlite3"
        bad.write_text("<html>not a database</html>")
        with self.assertRaisesRegex(contract.MissingInput, "not a jlcparts database"):
            parts.update(bad.as_uri())
        self.assertEqual(len(parts.search([])), 3)
        self.assertEqual([p.name for p in self.tmp.glob("*.part")], [])


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.headers = {}


class TestDatasheet(Library):
    def test_saves_the_pdf_under_the_lcsc_number(self):
        self.install()
        with mock.patch("irona.parts.urlopen", return_value=FakeResponse(b"%PDF-1.7 hello")):
            path = parts.datasheet("C529")
        self.assertEqual(path.name, "C529_STM32G431CBU6.pdf")
        self.assertEqual(path.read_bytes(), b"%PDF-1.7 hello")

    def test_a_web_page_is_not_saved_as_a_datasheet(self):
        self.install()
        with mock.patch("irona.parts.urlopen", return_value=FakeResponse(b"<html>viewer</html>")):
            with self.assertRaisesRegex(contract.MissingInput, "https://example.com/g431.pdf"):
                parts.datasheet("C529")
        self.assertEqual(list(self.tmp.rglob("*.pdf")), [])


class TestCli(Library):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["parts", *argv])
        return code, json.loads(out.getvalue())

    def test_search(self):
        self.install()
        code, data = self.run_cli("search", "stm32", "--attr", "core=m4")
        self.assertEqual((code, [p["lcsc"] for p in data["parts"]]), (0, ["C529"]))

    def test_missing_library_is_exit_10(self):
        code, data = self.run_cli("search", "stm32")
        self.assertEqual((code, data["code"]), (contract.EXIT_MISSING, "MISSING_INPUT"))


class TestMcp(Library):
    def test_the_assistant_can_search_and_open_a_part(self):
        self.install()
        ws = mcp_tools.Workspace()
        found = mcp_tools.call(ws, "search_parts", {"query": "stm32 motor"})
        self.assertEqual([p["lcsc"] for p in found["parts"]], ["C529"])
        [part] = mcp_tools.call(ws, "get_part", {"number": "C529"})["parts"]
        self.assertEqual(part["attributes"]["CAN"], "FDCAN")

    def test_no_library_is_a_tool_error(self):
        with self.assertRaisesRegex(mcp_tools.ToolError, "irona parts update"):
            mcp_tools.call(mcp_tools.Workspace(), "search_parts", {"query": "x"})


if __name__ == "__main__":
    unittest.main()
