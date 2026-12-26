"""Add card pictures exported from the bot's Cards page (Export labelled) to the database.

    python scripts/units/import_cards.py clash-of-bots-cards.zip [--variant default]

Each picture goes to detection/<resolution>/cards/<unit id>[-n].png and is listed in that unit's
detection.cards. A picture whose unit id is not in the database, or a file that is already listed, is
skipped with a message, and so is a picture the unit already has. Afterwards look at the new pictures, record
the review (scripts/privacy_check.py approve), run scripts/units/validate.py and open a pull request.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "assets" / "units"


def unit_files() -> dict[str, Path]:
    return {p.stem: p for p in (ROOT / "units").rglob("*.json")}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("zip", type=Path)
    p.add_argument("--variant", default="default")
    a = p.parse_args(argv)
    units = unit_files()
    added = skipped = 0
    with zipfile.ZipFile(a.zip) as z:
        meta = json.loads(z.read("cards.json"))
        for card in meta.get("cards", []):
            uid, src, res = card["unit"], card["file"], card.get("resolution", "1600x900")
            if uid not in units:
                print(f"skip {src}: unit '{uid}' is not in the database")
                skipped += 1
                continue
            unit = json.loads(units[uid].read_text("utf-8"))
            listed = {c["file"] for c in unit["detection"]["cards"]}
            data = z.read(src)
            if any((ROOT / f).is_file() and (ROOT / f).read_bytes() == data for f in listed):
                print(f"skip {src}: {uid} already has this picture")
                skipped += 1
                continue
            n, dest = 1, f"detection/{res}/cards/{uid}.png"
            while dest in listed or (ROOT / dest).exists():
                n += 1
                dest = f"detection/{res}/cards/{uid}-{n}.png"
            target = ROOT / dest
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            unit["detection"]["cards"].append({"file": dest, "resolution": res, "variant": a.variant})
            units[uid].write_text(json.dumps(unit, indent=2, ensure_ascii=False) + "\n", "utf-8")
            print(f"{uid}: {dest}")
            added += 1
    print(f"{added} picture(s) added, {skipped} skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
