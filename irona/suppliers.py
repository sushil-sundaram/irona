"""Live part lookups at DigiKey and Mouser, with the user's own keys from the environment.

Nothing is written to disk and the two suppliers are never merged: Mouser's API terms forbid storing its data
or mixing it with others' without saying whose it is.
"""

import json
import os
from typing import Any, Callable, Dict, List
from urllib.parse import urlencode
from urllib.request import Request, urlopen

LIMIT = 5


def _call(url: str, body: bytes, headers: Dict[str, str]) -> Dict[str, Any]:
    request = Request(url, data=body, headers={"User-Agent": "irona", **headers})
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def _digikey(mpn: str, client_id: str, secret: str) -> List[Dict[str, Any]]:
    token = _call("https://api.digikey.com/v1/oauth2/token",
                  urlencode({"client_id": client_id, "client_secret": secret,
                             "grant_type": "client_credentials"}).encode(),
                  {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]
    data = _call("https://api.digikey.com/products/v4/search/keyword",
                 json.dumps({"Keywords": mpn, "Limit": LIMIT}).encode(),
                 {"Authorization": f"Bearer {token}", "X-DIGIKEY-Client-Id": client_id,
                  "Content-Type": "application/json"})
    return [{"mpn": p.get("ManufacturerProductNumber", ""),
             "manufacturer": (p.get("Manufacturer") or {}).get("Name", ""),
             "description": (p.get("Description") or {}).get("ProductDescription", ""),
             "datasheet": p.get("DatasheetUrl") or "", "url": p.get("ProductUrl") or "",
             "stock": p.get("QuantityAvailable"),
             "prices": [{"qty": 1, "price": p["UnitPrice"]}] if p.get("UnitPrice") else []}
            for p in data.get("Products", [])[:LIMIT]]


def _mouser(mpn: str, key: str) -> List[Dict[str, Any]]:
    data = _call("https://api.mouser.com/api/v1/search/keyword?" + urlencode({"apiKey": key}),
                 json.dumps({"SearchByKeywordRequest": {"keyword": mpn, "records": LIMIT}}).encode(),
                 {"Content-Type": "application/json"})
    if data.get("Errors"):
        raise ValueError("; ".join(str(e.get("Message", e)) for e in data["Errors"]))
    out = []
    for p in (data.get("SearchResults") or {}).get("Parts", [])[:LIMIT]:
        stock = str(p.get("AvailabilityInStock") or "")
        out.append({"mpn": p.get("ManufacturerPartNumber", ""), "manufacturer": p.get("Manufacturer", ""),
                    "description": p.get("Description", ""), "datasheet": p.get("DataSheetUrl") or "",
                    "url": p.get("ProductDetailUrl") or "", "stock": int(stock) if stock.isdigit() else 0,
                    "prices": [{"qty": b.get("Quantity"), "price": b.get("Price")} for b in p.get("PriceBreaks", [])]})
    return out


def _ask(function: Callable, mpn: str, names: List[str]) -> Dict[str, Any]:
    keys = [os.environ.get(n, "") for n in names]
    if not all(keys):
        return {"not_run": f"set {' and '.join(names)} on this computer"}
    try:
        return {"parts": function(mpn, *keys)}
    except (OSError, ValueError, KeyError) as e:
        message = str(e)
        for key in keys:
            message = message.replace(key, "***")
        return {"error": message}


def search(mpn: str) -> Dict[str, Any]:
    return {"digikey": _ask(_digikey, mpn, ["DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET"]),
            "mouser": _ask(_mouser, mpn, ["MOUSER_SEARCH_API_KEY"])}
