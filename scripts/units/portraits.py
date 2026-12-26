"""Troop-bar portraits for every unit, rendered from the game's own icons (sc/ui.sc).

    pip install zstandard==0.25.0 texture2ddecoder==1.0.6 numpy opencv-python-headless
    python scripts/units/portraits.py <split_install_time_asset_pack.apk | extracted assets folder>

A troop-bar card shows the unit's icon (the unit file's "icon" export) scaled to the card's width and
standing on the card's bottom edge; the bot compares the card's portrait band (below the count, above the
level badge) with this picture. For each home-village unit this writes
detection/<resolution>/portraits/<id>.png: that band as BGRA with a MARGIN px border on every side (so
the bot can allow for a few pixels of offset), transparent where the icon has no paint (the card
background shows there in the game), and records it as detection.portrait in the unit file.

Only the small band is stored, not the whole icon. The pictures are Supercell's; see README.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sc import ScFile  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "assets" / "units"
MARGIN = 6
# Card geometry at 1600x900 (measured on real cards): the icon is ART_WIDTH px wide with its bottom on
# row ART_BOTTOM of the card strip (bar top = y 730); the portrait band is rows 795-838 and starts
# BAND_X px into the icon (14 px into the card).
GEOMETRY = {"1600x900": {"art_width": 106, "art_bottom": 152, "band_top": 65, "band_h": 43, "band_x": 12,
                         "band_w": 83}}


def portrait(icon: np.ndarray, g: dict, margin: int = MARGIN) -> np.ndarray:
    """The card's portrait band (BGRA) out of an icon picture, with `margin` px around it."""
    scale = g["art_width"] / icon.shape[1]
    art = cv2.resize(icon, (g["art_width"], max(1, round(icon.shape[0] * scale))), interpolation=cv2.INTER_AREA)
    top = g["art_bottom"] - art.shape[0]  # icon's top row in the card strip (may be above the card)
    canvas = np.zeros((g["band_h"] + 2 * margin, g["band_w"] + 2 * margin, 4), np.uint8)
    for y in range(canvas.shape[0]):
        sy = g["band_top"] - margin + y - top
        if 0 <= sy < art.shape[0]:
            x0 = g["band_x"] - margin
            src = art[sy, max(0, x0):x0 + canvas.shape[1]]
            canvas[y, max(0, -x0):max(0, -x0) + len(src)] = src
    return canvas


def read_ui(source: Path) -> ScFile:
    if source.is_file():
        with zipfile.ZipFile(source) as z:
            return ScFile(z.read("assets/sc/ui.sc"))
    base = source / "assets" if (source / "assets").is_dir() else source
    return ScFile.open(base / "sc" / "ui.sc")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path)
    p.add_argument("--resolution", default="1600x900", choices=sorted(GEOMETRY))
    a = p.parse_args(argv)
    g = GEOMETRY[a.resolution]
    ui = read_ui(a.source)
    folder = ROOT / "detection" / a.resolution / "portraits"
    folder.mkdir(parents=True, exist_ok=True)
    done, skipped = 0, []
    for path in sorted((ROOT / "units").rglob("*.json")):
        unit = json.loads(path.read_text("utf-8"))
        icon = unit.get("icon")
        if unit.get("village") != "home" or not icon:
            continue
        if icon not in ui.exports or (picture := ui.render(icon)) is None:
            skipped.append(f"{unit['id']} ({icon})")
            continue
        rel = f"detection/{a.resolution}/portraits/{unit['id']}.png"
        cv2.imwrite(str(ROOT / rel), portrait(picture, g))
        unit["detection"]["portrait"] = {"file": rel, "resolution": a.resolution, "margin": MARGIN,
                                         "export": icon, "game_version": unit["source"]["game_version"]}
        path.write_text(json.dumps(unit, indent=2, ensure_ascii=False) + "\n", "utf-8")
        done += 1
    print(f"{done} portraits written to {folder.relative_to(ROOT)}")
    if skipped:
        print("no picture for: " + ", ".join(skipped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
