import io
import json
import os
import unittest
from unittest import mock

from irona import suppliers

KEYS = {"DIGIKEY_CLIENT_ID": "id", "DIGIKEY_CLIENT_SECRET": "secret", "MOUSER_SEARCH_API_KEY": "mkey"}
TOKEN = {"access_token": "tok"}
DIGIKEY = {"Products": [{"ManufacturerProductNumber": "DRV8323RSRGZR", "Manufacturer": {"Name": "Texas Instruments"},
                         "Description": {"ProductDescription": "Gate driver"}, "DatasheetUrl": "https://example.com/d.pdf",
                         "ProductUrl": "https://digikey.example/p", "QuantityAvailable": 12, "UnitPrice": 4.5}]}
MOUSER = {"Errors": [], "SearchResults": {"Parts": [{"ManufacturerPartNumber": "DRV8323RSRGZR",
          "Manufacturer": "Texas Instruments", "Description": "Gate driver", "DataSheetUrl": "",
          "ProductDetailUrl": "https://mouser.example/p", "AvailabilityInStock": "7",
          "PriceBreaks": [{"Quantity": 1, "Price": "$4.60", "Currency": "USD"}]}]}}


def answers(table):
    """A urlopen that answers by the first matching piece of the URL."""
    def urlopen(request, timeout):
        for piece, answer in table.items():
            if piece in request.full_url:
                if isinstance(answer, Exception):
                    raise answer
                return io.BytesIO(json.dumps(answer).encode())
        raise AssertionError(request.full_url)
    return urlopen


class Suppliers(unittest.TestCase):
    def search(self, env, table):
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("irona.suppliers.urlopen", answers(table)):
            return suppliers.search("DRV8323RSRGZR")

    def test_without_keys_nothing_is_asked_and_it_says_which_are_needed(self):
        out = self.search({}, {})
        self.assertIn("DIGIKEY_CLIENT_ID", out["digikey"]["not_run"])
        self.assertIn("MOUSER_SEARCH_API_KEY", out["mouser"]["not_run"])

    def test_results_stay_labelled_by_supplier(self):
        out = self.search(KEYS, {"oauth2/token": TOKEN, "digikey.com/products": DIGIKEY, "mouser.com": MOUSER})
        [d], [m] = out["digikey"]["parts"], out["mouser"]["parts"]
        self.assertEqual((d["mpn"], d["manufacturer"], d["stock"], d["prices"]),
                         ("DRV8323RSRGZR", "Texas Instruments", 12, [{"qty": 1, "price": 4.5}]))
        self.assertEqual((m["stock"], m["prices"], m["url"]),
                         (7, [{"qty": 1, "price": "$4.60"}], "https://mouser.example/p"))

    def test_a_failure_at_one_supplier_is_reported_without_the_key(self):
        out = self.search(KEYS, {"oauth2/token": TOKEN, "digikey.com/products": DIGIKEY,
                                 "mouser.com": OSError("refused https://api.mouser.com/?apiKey=mkey")})
        self.assertIn("refused", out["mouser"]["error"])
        self.assertNotIn("mkey", json.dumps(out))
        self.assertEqual(len(out["digikey"]["parts"]), 1)

    def test_mouser_reports_errors_in_the_body(self):
        out = self.search({"MOUSER_SEARCH_API_KEY": "mkey"}, {"mouser.com": {"Errors": [{"Message": "Invalid key"}]}})
        self.assertIn("Invalid key", out["mouser"]["error"])


if __name__ == "__main__":
    unittest.main()
