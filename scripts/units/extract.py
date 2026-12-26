"""Build units/*.json from the game's own data files.

Usage:
    python scripts/units/extract.py <split_install_time_asset_pack.apk | extracted assets folder> [--version 18.647.5]

The asset pack is copied from a phone with the game installed:
    adb shell pm path com.supercell.clashofclans        # lists base.apk and split_*.apk
    adb pull <path>/split_install_time_asset_pack.apk

The logic CSVs inside it are signed and LZMA-compressed ("Sig:" + 64-byte signature, then LZMA with a
4-byte size). The first CSV row names the columns, the second gives their types; a unit's first row
carries its name and later rows (empty name) are its next levels. Empty cells in a level row repeat the
previous level's value.

Only units a player can bring to a battle are kept: trainable troops, super troops, siege machines,
event troops, spells, heroes and pets, for the home village and the builder base.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import lzma
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "assets" / "units"
UNITS = ROOT / "units"
SCHEMA_VERSION = 1


def decode(raw: bytes) -> str:
    if raw[:4] == b"Sig:":
        raw = raw[68:]
    if raw[:1] == b"\x5d":  # LZMA properties byte; the stored size is 4 bytes, LZMA-alone wants 8
        raw = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(raw[:9] + b"\x00" * 4 + raw[9:])
    return raw.decode("utf-8")


class Source:
    """Reads assets/<path> from the asset pack APK or from an extracted folder."""

    def __init__(self, path: Path):
        self.path = path
        self.zip = zipfile.ZipFile(path) if path.is_file() else None

    def read(self, name: str) -> str:
        if self.zip is not None:
            return decode(self.zip.read(f"assets/{name}"))
        base = self.path / "assets" if (self.path / "assets").is_dir() else self.path
        return decode((base / name).read_bytes())

    def table(self, name: str) -> list[dict]:
        """One dict per unit: the first row's values plus "levels", a list of full rows (filled down)."""
        rows = list(csv.reader(io.StringIO(self.read(name))))
        head, types = rows[0], rows[1]
        units: list[dict] = []
        prev: dict | None = None
        for raw in rows[2:]:
            row = {}
            for key, kind, cell in zip(head, types, raw, strict=False):
                row[key] = _value(cell, kind)
            if row.get(head[0]):
                prev = row
                units.append({"row": row, "levels": [row]})
            elif prev is not None and units:
                filled = {k: (v if v is not None else units[-1]["levels"][-1].get(k)) for k, v in row.items()}
                units[-1]["levels"].append(filled)
        return units


def _value(cell: str, kind: str):
    if cell == "":
        return None
    kind = kind.lower()
    if kind == "int":
        try:
            return int(cell)
        except ValueError:
            return None
    if kind == "boolean":
        return cell.upper() == "TRUE"
    return cell


def slug(name: str) -> str:
    s = re.sub(r"[.'’]", "", name.lower())  # C.O.O.K.I.E, L.A.S.S.I, Santa's Surprise
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def _texts(src: Source) -> dict[str, str]:
    rows = list(csv.reader(io.StringIO(src.read("localization/texts.csv"))))
    return {r[0]: r[1] for r in rows[2:] if len(r) >= 2}


def _targets(row: dict) -> dict:
    return {"ground": bool(row.get("GroundTargets", True) if row.get("GroundTargets") is not None else True),
            "air": bool(row.get("AirTargets") or False)}


def _level_stats(levels: list[dict], keys: dict[str, str], level_key: str | None) -> list[dict]:
    out = []
    for i, lv in enumerate(levels, 1):
        item = {"level": lv.get(level_key) or i if level_key else i}
        for out_key, col in keys.items():
            if lv.get(col) is not None:
                item[out_key] = lv[col]
        out.append(item)
    return out


TROOP_LEVEL_KEYS = {"hitpoints": "Hitpoints", "dps": "DPS", "lab_level": "LaboratoryLevel",
                    "upgrade_cost": "UpgradeCost", "upgrade_resource": "UpgradeResource",
                    "upgrade_hours": "UpgradeTimeH"}
SPELL_LEVEL_KEYS = {"damage": "Damage", "radius": "Radius", "hits": "NumberOfHits",
                    "boost_ms": "BoostTimeMS", "damage_boost_percent": "DamageBoostPercent",
                    "speed_boost": "SpeedBoost", "lab_level": "LaboratoryLevel",
                    "upgrade_cost": "UpgradeCost", "upgrade_resource": "UpgradeResource",
                    "upgrade_hours": "UpgradeTimeH"}
HERO_LEVEL_KEYS = {"hitpoints": "Hitpoints", "dps": "DPS", "required_town_hall": "RequiredTownHallLevel",
                   "upgrade_cost": "UpgradeCost", "upgrade_resource": "UpgradeResource",
                   "upgrade_hours": "UpgradeTimeH"}


def characters(src: Source, names: dict[str, str]) -> list[dict]:
    supers = {r["row"]["Replacement"]: r["row"] for r in src.table("logic/super_licences.csv")}
    by_name = {}
    out = []
    for u in src.table("logic/characters.csv"):
        r = u["row"]
        building = r.get("ProductionBuilding")
        if (not building or r.get("DisableProduction") or r.get("Deprecated") or r.get("IsSecondaryTroop")
                or r["Name"].startswith("Defensive ") or r["Name"].endswith("_DEF")):
            continue
        village = "builder" if (r.get("VillageType") or 0) == 1 else "home"
        if building == "Siege Workshop":
            kind = "siege"
        elif r.get("EnabledBySuperLicence"):
            kind = "super_troop"
        elif r.get("EnabledByCalendar"):
            kind = "event_troop"
        else:
            kind = "troop"
        name = names.get(r.get("TID") or "", r["Name"])
        unit = {
            "id": slug(name), "name": name, "game_name": r["Name"], "global_id": r.get("GlobalID"),
            "kind": kind, "village": village, "housing_space": r.get("HousingSpace"),
            "dark": building == "Dark Barracks", "flying": bool(r.get("IsFlying")),
            "targets": _targets(r), "preferred_target": r.get("PreferedTargetBuildingClass")
            or r.get("PreferedTargetBuilding"),
            "speed": r.get("Speed"), "range_tiles": (r["AttackRange"] / 100) if r.get("AttackRange") else None,
            "attack_speed_ms": r.get("AttackSpeed"), "damage_radius": r.get("DamageRadius"),
            "unlock_town_hall": r.get("UnlockByTH"), "icon": r.get("IconExportName"),
            "levels": _level_stats(u["levels"], TROOP_LEVEL_KEYS, "VisualLevel"),
        }
        lic = supers.get(r["Name"])
        if lic:
            unit["super_of"] = slug(names.get(_tid_of(src, lic["Original"]), lic["Original"]))
            unit["super_min_original_level"] = lic.get("MinOriginalLevel")
        by_name[r["Name"]] = unit
        out.append(unit)
    return out


_TID_CACHE: dict[str, str] = {}


def _tid_of(src: Source, game_name: str) -> str:
    if not _TID_CACHE:
        for u in src.table("logic/characters.csv"):
            _TID_CACHE[u["row"]["Name"]] = u["row"].get("TID") or ""
    return _TID_CACHE.get(game_name, "")


def spells(src: Source, names: dict[str, str]) -> list[dict]:
    out = []
    for u in src.table("logic/spells.csv"):
        r = u["row"]
        if not r.get("ProductionBuilding") or r.get("DisableProduction") or r.get("Deprecated"):
            continue
        name = names.get(r.get("TID") or "", r["Name"])
        out.append({
            "id": slug(name), "name": name, "game_name": r["Name"], "global_id": r.get("GlobalID"),
            "kind": "event_spell" if r.get("EnabledByCalendar") else "spell",
            "village": "builder" if (r.get("VillageType") or 0) == 1 else "home",
            "housing_space": r.get("HousingSpace"), "dark": r.get("ProductionBuilding") == "Dark Spell Factory",
            "icon": r.get("IconExportName"),
            "levels": _level_stats(u["levels"], SPELL_LEVEL_KEYS, "Level"),
        })
    return out


def heroes(src: Source, names: dict[str, str]) -> list[dict]:
    out = []
    for u in src.table("logic/heroes.csv"):
        r = u["row"]
        name = names.get(r.get("TID") or "", r["Name"])
        out.append({
            "id": slug(name), "name": name, "game_name": r["Name"], "global_id": r.get("GlobalID"),
            "kind": "hero", "village": "builder" if (r.get("VillageType") or 0) == 1 else "home",
            "housing_space": None, "dark": False, "flying": bool(r.get("IsFlying")), "targets": _targets(r),
            "speed": r.get("Speed"), "range_tiles": (r["AttackRange"] / 100) if r.get("AttackRange") else None,
            "attack_speed_ms": r.get("AttackSpeed"), "unlock_town_hall": r.get("RequiredTownHallLevel"),
            "icon": r.get("IconExportName"),
            "levels": _level_stats(u["levels"], HERO_LEVEL_KEYS, "VisualLevel"),
        })
    return out


def pets(src: Source, names: dict[str, str]) -> list[dict]:
    out, seen = [], set()
    for u in src.table("logic/pets.csv"):
        r = u["row"]
        tid = r.get("TID") or ""
        if r.get("Deprecated") or tid in seen:  # "Phoenix Egg" shares the Phoenix TID
            continue
        seen.add(tid)
        name = names.get(tid, r["Name"])
        out.append({
            "id": slug(name), "name": name, "game_name": r["Name"], "global_id": r.get("GlobalID"),
            "kind": "pet", "village": "home", "housing_space": None, "dark": False,
            "flying": bool(r.get("IsFlying")), "targets": _targets(r), "speed": r.get("Speed"),
            "range_tiles": (r["AttackRange"] / 100) if r.get("AttackRange") else None,
            "attack_speed_ms": r.get("AttackSpeed"), "icon": r.get("IconExportName"),
            "levels": _level_stats(u["levels"], TROOP_LEVEL_KEYS, "TroopLevel"),
        })
    return out


def build(src: Source, game_version: str) -> list[dict]:
    names = _texts(src)
    units = characters(src, names) + spells(src, names) + heroes(src, names) + pets(src, names)
    ids: dict[str, int] = {}
    for u in units:  # the same English name twice (event copy of a troop): keep ids unique
        key = (u["village"], u["id"])
        n = ids.get(key, 0)
        ids[key] = n + 1
        if u["village"] == "builder":
            u["id"] = f"bb_{u['id']}"
        if n:
            u["id"] = f"{u['id']}_{slug(u['game_name'])}"
        u["source"] = {"game_version": game_version}
        u["detection"] = {"cards": []}
    return units


def write(units: list[dict], game_version: str) -> None:
    old = {p.stem: json.loads(p.read_text("utf-8")) for p in UNITS.rglob("*.json")}
    if UNITS.exists():
        shutil.rmtree(UNITS)
    for u in units:
        prev = old.get(u["id"])
        if prev:  # detection data is curated by hand / the labelling tool: never overwrite it
            u["detection"] = prev.get("detection", u["detection"])
        path = UNITS / u["kind"] / f"{u['id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(u, indent=2, ensure_ascii=False) + "\n", "utf-8")
    index = {"schema_version": SCHEMA_VERSION, "game_version": game_version,
             "units": sorted(({"id": u["id"], "name": u["name"], "kind": u["kind"], "village": u["village"],
                               "path": f"units/{u['kind']}/{u['id']}.json"} for u in units),
                             key=lambda x: (x["village"], x["kind"], x["id"]))}
    (ROOT / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", "utf-8")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path, help="split_install_time_asset_pack.apk or its extracted folder")
    p.add_argument("--version", required=True, help="game version the files come from, e.g. 18.647.5")
    a = p.parse_args(argv)
    units = build(Source(a.source), a.version)
    write(units, a.version)
    kinds: dict[str, int] = {}
    for u in units:
        kinds[u["kind"]] = kinds.get(u["kind"], 0) + 1
    print(f"{len(units)} units from game {a.version}: " + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
