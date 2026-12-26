# Unit database

Every unit a player can bring to a battle, with stats per level from the game's own files, and the troop-bar
pictures the bot recognises each unit by.

| Path | What |
|---|---|
| `units/<kind>/<id>.json` | One unit: name, kind, village, housing, targets, speed, range, stats per level, pictures |
| `index.json` | All unit ids with kind, village and path, plus the game version the data comes from |
| `detection/<resolution>/portraits/` | The card strip of each unit's icon, rendered from the game's files |
| `detection/<resolution>/cards/` | Labelled card pictures, where a card's art differs from the icon |
| `VERSION` | Data version shown by the app; raise it when the data changes |

Kinds: `troop`, `super_troop`, `event_troop`, `siege`, `spell`, `event_spell`, `hero`, `pet`. Builder base
units have `village: builder` and ids starting with `bb_`.

## After a game update

```bash
adb shell pm path com.supercell.clashofclans          # find the install folder
adb pull <folder>/split_install_time_asset_pack.apk
adb shell dumpsys package com.supercell.clashofclans | grep versionName
python scripts/units/extract.py split_install_time_asset_pack.apk --version <versionName>
uv run --with zstandard==0.25.0 --with texture2ddecoder==1.0.6 python scripts/units/portraits.py split_install_time_asset_pack.apk
uv run --with jsonschema==4.23.0 python scripts/units/validate.py
```

`extract.py` rewrites the stats and keeps each unit's `detection` block. Card pictures labelled in the app
(Cards page, **Export labelled**) are added with `python scripts/units/import_cards.py <zip>`: crop only the
portrait, without the count and the level badge. Every new or changed picture needs a review by eye
(`scripts/privacy_check.py approve`, rule 12 in [docs/RULES.md](../../docs/RULES.md)).

Unit names, stats and icons are read from Clash of Clans and belong to Supercell. This project is
non-commercial and is not affiliated with, endorsed, sponsored or approved by Supercell.
