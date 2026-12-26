"""Town Hall level of a scouted base (#34), for the "no Town Hall above" filter of the search."""

from __future__ import annotations

from cob.vision.frame import Frame
from cob.vision.match import match
from cob.vision.templates import TemplateStore

LEVELS = range(13, 19)  # the levels with a picture (town_hall_<level>.png)


def read_town_hall(frame: Frame, store: TemplateStore) -> int | None:
    """The level, or None when no known Town Hall is seen (below 13, newer than 18, or covered)."""
    hits = [(hit.score, level) for level in LEVELS
            if (hit := match(frame, store.get(f"town_hall_{level}"))) is not None]
    return max(hits)[1] if hits else None
