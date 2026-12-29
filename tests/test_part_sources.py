"""The user wants no lookups at community-run services without much trust (2026-12-29)."""

import unittest
from pathlib import Path
from unittest import mock

from irona.happy import lifecycle_audit, spice_spec_fetcher


class OfficialSourcesOnly(unittest.TestCase):
    def test_no_code_names_the_jlcsearch_service(self):
        root = Path(__file__).resolve().parents[1] / "irona"
        naming = [p.name for p in root.rglob("*.py") if "jlcsearch" in p.read_text(encoding="utf-8").lower()]
        self.assertEqual(naming, [])

    def test_without_keys_a_spec_or_lifecycle_lookup_asks_nobody(self):
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch("urllib.request.urlopen", side_effect=OSError("offline")) as urlopen:
            self.assertEqual(spice_spec_fetcher.fetch_specs("LM358DR"), (None, None))
            lifecycle_audit.audit_component("LM358DR", [], None, 0)
            lifecycle_audit.find_alternatives("LM358DR", [], 0)
        self.assertEqual([c.args[0].full_url for c in urlopen.call_args_list], [])


if __name__ == "__main__":
    unittest.main()
