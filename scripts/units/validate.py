"""Check every unit file against unit.schema.json, plus the rules a schema cannot express:
unique ids, file path = units/<kind>/<id>.json, index.json in step with the files, super_of pointing at a
real troop, detection pictures and portraits that exist, and every picture used by exactly one unit.

    uv run --with jsonschema==4.23.0 python scripts/units/validate.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2] / "assets" / "units"


def main() -> int:
    schema = json.loads((Path(__file__).parent / "unit.schema.json").read_text("utf-8"))
    validator = Draft202012Validator(schema)
    errors: list[str] = []
    units: dict[str, dict] = {}
    for path in sorted((ROOT / "units").rglob("*.json")):
        rel = path.relative_to(ROOT).as_posix()
        try:
            unit = json.loads(path.read_text("utf-8"))
        except ValueError as exc:
            errors.append(f"{rel}: not JSON ({exc})")
            continue
        for err in validator.iter_errors(unit):
            where = "/".join(str(p) for p in err.absolute_path) or "(root)"
            errors.append(f"{rel}: {where}: {err.message}")
        uid = unit.get("id")
        if uid in units:
            errors.append(f"{rel}: duplicate id {uid}")
        units[uid] = unit
        want = f"units/{unit.get('kind')}/{uid}.json"
        if rel != want:
            errors.append(f"{rel}: should be at {want}")
        levels = [lv.get("level") for lv in unit.get("levels", [])]
        if levels != sorted(levels) or len(set(levels)) != len(levels):
            errors.append(f"{rel}: levels not strictly increasing: {levels}")
    pictures: dict[str, str] = {}
    for uid, unit in units.items():
        sup = unit.get("super_of")
        if sup and units.get(sup, {}).get("kind") != "troop":
            errors.append(f"{uid}: super_of {sup} is not a troop")
        for card in unit.get("detection", {}).get("cards", []):
            f = card.get("file", "")
            if not (ROOT / f).is_file():
                errors.append(f"{uid}: missing picture {f}")
            if f in pictures:
                errors.append(f"{uid}: picture {f} already used by {pictures[f]}")
            pictures[f] = uid
        portrait = unit.get("detection", {}).get("portrait")
        if portrait:
            f = portrait.get("file", "")
            if not (ROOT / f).is_file():
                errors.append(f"{uid}: missing portrait {f}")
            if f in pictures:
                errors.append(f"{uid}: portrait {f} already used by {pictures[f]}")
            pictures[f] = uid
    for png in (ROOT / "detection").rglob("*.png"):
        rel = png.relative_to(ROOT).as_posix()
        if rel not in pictures:
            errors.append(f"{rel}: picture not used by any unit")
    index = json.loads((ROOT / "index.json").read_text("utf-8"))
    listed = {u["id"]: u for u in index.get("units", [])}
    if set(listed) != set(units):
        errors.append(f"index.json out of step: missing {sorted(set(units) - set(listed))}, "
                      f"extra {sorted(set(listed) - set(units))}")
    for e in errors:
        print(e)
    print(f"{len(units)} units, {len(pictures)} pictures: " + ("OK" if not errors else f"{len(errors)} problems"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
