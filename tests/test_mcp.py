import re
import io
import json
import os

from tests.helpers import ProjectTestCase

from irona.mcp_tools import ToolError, Workspace, call, validate
from irona.design_context import DesignContext
from irona.mcp_server import MCPServer


class TestDesignContext(ProjectTestCase):
    def test_pins_nets_and_fields(self):
        ctx = DesignContext.load(self.project_dir)
        u1 = ctx.component_detail("u1")  # case-insensitive
        pins = {p["pad"]: p for p in u1["pins"]}
        self.assertEqual((pins["2"]["name"], pins["2"]["net"]), ("SW", "SW_NODE"))
        self.assertIn("L1.1", pins["2"]["connected_to"])
        self.assertEqual(pins["5"]["name"], "EN")
        fb = ctx.net_detail("FB")
        self.assertEqual(sorted(n["ref"] for n in fb["nodes"]), ["R1", "R2", "U1"])
        ov = ctx.overview()
        self.assertEqual(ov["component_count"], 11)
        self.assertIn("U1", ov["missing_mpn"])  # sample has no MPN fields

    def test_reads_mpn_and_datasheet_fields(self):
        url = "https://www.ti.com/lit/ds/symlink/tps54202.pdf"
        sch = re.sub(r'\(property "Datasheet" "[^"]*"', f'(property "Datasheet" "{url}"', self.sch.read_text())
        sch = re.sub(r'\(property "Value" "TPS54202"',
                     '(property "MPN" "TPS54202DDCR" (at 0 0 0))\n(property "Manufacturer" "Texas Instruments" (at 0 0 0))\n'
                     '(property "Value" "TPS54202"', sch)
        self.sch.write_text(sch)
        u1 = DesignContext.load(self.project_dir).component_detail("U1")
        self.assertEqual((u1["mpn"], u1["manufacturer"]), ("TPS54202DDCR", "Texas Instruments"))
        self.assertEqual(u1["datasheet"], url)


class TestTools(ProjectTestCase):
    def test_validation_and_errors(self):
        ws = Workspace(self.project_dir)
        self.assertIsNone(validate({"type": "object", "properties": {"refs": {"type": "array", "items": {"type": "string"}}},
                                    "required": ["refs"]}, {"refs": ["U1"]}))
        with self.assertRaises(ToolError):
            call(ws, "get_component", {"refs": "U1"})
        with self.assertRaises(ToolError):
            call(ws, "get_component", {"refs": ["U99"]})
        with self.assertRaises(ToolError):
            call(Workspace(), "get_design_overview", {})
        self.assertEqual(call(ws, "list_components", {"filter": "0805"})["count"], 8)

    def test_cache_reloads_after_save(self):
        ws = Workspace(self.project_dir)
        first = ws.context()
        self.assertIs(ws.context(), first)
        os.utime(self.pcb, ns=(self.pcb.stat().st_atime_ns, self.pcb.stat().st_mtime_ns + 10**9))
        self.assertIsNot(ws.context(), first)


class TestMCPServer(ProjectTestCase):
    def converse(self, *messages, project=True):
        server = MCPServer(self.project_dir if project else None, search_root=self.project_dir.parent)
        out = io.StringIO()
        server.serve(io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_session(self):
        replies = self.converse(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_net", "arguments": {"net": "BOOT"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_net", "arguments": {"net": "NOPE"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "nope"},
        )
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, 5])  # notification got no reply
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        names = {t["name"] for t in replies[1]["result"]["tools"]}
        self.assertLessEqual({"get_design_overview", "get_component", "run_design_review", "find_projects"}, names)
        net = json.loads(replies[2]["result"]["content"][0]["text"])
        self.assertEqual(sorted(n["ref"] for n in net["nodes"]), ["C5", "U1"])
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(replies[4]["error"]["code"], -32601)

    def test_project_argument_and_discovery(self):
        replies = self.converse(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "find_projects", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "get_design_overview", "arguments": {"project": str(self.pcb)}}},
            project=False)
        self.assertIn(str(self.project_dir), json.loads(replies[0]["result"]["content"][0]["text"])["projects"])
        self.assertEqual(json.loads(replies[1]["result"]["content"][0]["text"])["component_count"], 11)

