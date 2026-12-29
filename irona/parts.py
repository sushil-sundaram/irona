"""The local parts library: the JLCPCB/LCSC catalogue on this computer, with datasheet links.

`irona parts update` downloads one SQLite file in the jlcparts format (github.com/yaqwsx/jlcparts) to
`$IRONA_PARTS` or `~/.local/share/irona/parts`. Searching it needs no network and no keys. The default file is
the in-stock subset (5 or more in stock) published by github.com/CDFER/jlcpcb-parts-database. Stock and prices
are as old as the download.
"""

import json
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.request import Request, urlopen

from irona.contract import MissingInput

SOURCE_URL = "https://cdfer.github.io/jlcpcb-parts-database/jlcpcb-components.sqlite3"
USER_AGENT = "irona"
_COLUMNS = ("lcsc", "mfr", "manufacturer", "package", "category", "subcategory", "library_type", "preferred",
            "description", "datasheet", "stock", "price", "attributes")
_SEARCHED = ("mfr", "description", "package", "manufacturer", "category", "subcategory")


def folder() -> Path:
    given = os.environ.get("IRONA_PARTS")
    return Path(given) if given else Path.home() / ".local/share/irona/parts"


def db_path() -> Path:
    return folder() / "jlcpcb.sqlite3"


def _open(url: str):
    return urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=60)


# ---------------------------------------------------------------------- download
def update(url: str = SOURCE_URL) -> Dict[str, Any]:
    """Download a jlcparts-format database and make it the library. The old one stays until the new one reads."""
    target = db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    try:
        try:
            with _open(url) as response, part.open("wb") as out:
                shutil.copyfileobj(response, out, 1 << 20)
        except OSError as e:
            raise MissingInput(f"Could not download {url}: {e}")
        try:
            with closing(sqlite3.connect(part)) as db:
                count = db.execute(f"SELECT COUNT(*) FROM (SELECT {', '.join(_COLUMNS)} FROM jlc_components)").fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise MissingInput(f"{url} is not a jlcparts database: {e}")
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    return {"file": str(target), "parts": count, "source": url}


# ---------------------------------------------------------------------- reading
def _connect() -> sqlite3.Connection:
    path = db_path()
    if not path.exists():
        raise MissingInput(f"No parts library at {path}. Run `irona parts update` to download it.")
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _select(db: sqlite3.Connection):
    """(SELECT ... FROM ..., the attribute columns). lcsc_components holds more attributes, when it is there."""
    columns = ", ".join(f"j.{c}" for c in _COLUMNS)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'lcsc_components'").fetchone():
        return (f"SELECT {columns}, l.attributes AS more FROM jlc_components j "
                "LEFT JOIN lcsc_components l ON l.lcsc = j.lcsc", ("j.attributes", "l.attributes"))
    return f"SELECT {columns}, NULL AS more FROM jlc_components j", ("j.attributes",)


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def _json(text: Optional[str], empty):
    try:
        return json.loads(text) if text else empty
    except ValueError:
        return empty


def _prices(text: str) -> List[Dict[str, float]]:
    """Price breaks. The database holds '1-9:2.5,10-:2.0', or in older rows a JSON list."""
    if text.startswith("["):
        return [{"qty": p["qFrom"], "price": p["price"]} for p in _json(text, [])]
    out = []
    for item in filter(None, text.split(",")):
        span, _, price = item.partition(":")
        out.append({"qty": int(span.partition("-")[0]), "price": float(price)})
    return out


def _part(row: sqlite3.Row) -> Dict[str, Any]:
    return {"lcsc": f"C{row['lcsc']}", "mpn": row["mfr"], "manufacturer": row["manufacturer"],
            "package": row["package"], "category": row["category"], "subcategory": row["subcategory"],
            "basic": row["library_type"] == "base", "preferred": bool(row["preferred"]), "stock": row["stock"],
            "description": row["description"], "datasheet": row["datasheet"], "prices": _prices(row["price"] or ""),
            "attributes": {**_json(row["more"], {}), **_json(row["attributes"], {})}}


def _has(attributes: Dict[str, Any], wanted: Dict[str, str]) -> bool:
    """Every wanted attribute: its name matches whole (any case), its value contains the text."""
    named = {name.lower(): str(value).lower() for name, value in attributes.items()}
    return all(name.lower() in named and value.lower() in named[name.lower()] for name, value in wanted.items())


def search(words: List[str], package: Optional[str] = None, min_stock: int = 0, basic: bool = False,
           attrs: Optional[Dict[str, str]] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """Parts matching every word, JLCPCB basic parts first, then preferred, then by stock."""
    with closing(_connect()) as db:
        sql, attribute_columns = _select(db)
        where, values = ["j.stock >= ?"], [min_stock]
        for word in words:
            where.append("(" + " OR ".join(f"j.{c} LIKE ? ESCAPE '\\'" for c in _SEARCHED) + ")")
            values += [_like(word)] * len(_SEARCHED)
        if package:
            where.append("j.package = ? COLLATE NOCASE")
            values.append(package)
        if basic:
            where.append("j.library_type = 'base'")
        for name in attrs or {}:
            where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in attribute_columns) + ")")
            values += [_like(name)] * len(attribute_columns)
        sql += (f" WHERE {' AND '.join(where)}"
                " ORDER BY j.library_type = 'base' DESC, j.preferred DESC, j.stock DESC, j.lcsc")
        out: List[Dict[str, Any]] = []
        for row in db.execute(sql, values):
            part = _part(row)
            if _has(part["attributes"], attrs or {}):
                out.append(part)
                if len(out) >= limit:
                    break
        return out


def get(number: str) -> List[Dict[str, Any]]:
    """The parts with this LCSC number (C12345) or manufacturer part number. Several makers can share one."""
    number = number.strip()
    lcsc = re.fullmatch(r"[Cc](\d+)", number)
    with closing(_connect()) as db:
        sql, _ = _select(db)
        rows = db.execute(f"{sql} WHERE j.lcsc = ?", (int(lcsc[1]),)).fetchall() if lcsc else []
        if not rows:
            rows = db.execute(f"{sql} WHERE j.mfr = ? COLLATE NOCASE ORDER BY j.stock DESC", (number,)).fetchall()
    return [_part(r) for r in rows]


def age_days() -> int:
    return int((time.time() - db_path().stat().st_mtime) // 86400)


# ---------------------------------------------------------------------- datasheets
def datasheet(number: str) -> Path:
    """Save one part's datasheet PDF under the library folder and return its path."""
    found = get(number)
    if not found:
        raise MissingInput(f"{number} is not in the parts library.")
    part = found[0]
    url = part["datasheet"]
    if not url:
        raise MissingInput(f"The library has no datasheet link for {part['lcsc']}.")
    name = re.sub(r"[^A-Za-z0-9._+-]+", "-", f"{part['lcsc']}_{part['mpn']}")
    path = folder() / "datasheets" / f"{name}.pdf"
    if path.exists():
        return path
    try:
        with _open(url) as response:
            data = response.read()
    except (OSError, ValueError) as e:
        raise MissingInput(f"Could not download {url}: {e}")
    if not data.startswith(b"%PDF"):
        raise MissingInput(f"{url} did not return a PDF. Open it in a browser and save it from there.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
