"""How full the elixir collectors of a scouted base are (#22, dead-base detection).

A village nobody plays has full collectors. At full zoom-out a collector's tank has three looks (low,
half, full); each has a template, and every spot takes the look that fits it best. Only the count of full
ones matters to the search; the attack also uses where they stand (#23). Dark elixir drills are not read.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from cob.vision.frame import Frame, clip_region, crop
from cob.vision.templates import TemplateStore

LOOKS = ("low", "half", "full")
MAX_COLLECTORS = 12  # more than any village has; bounds the work on a strange frame


@dataclass(frozen=True)
class Collectors:
    low: int = 0
    half: int = 0
    full: int = 0
    spots: tuple[tuple[int, int, str], ...] = ()  # (x, y, look): tank centres in frame pixels

    def __str__(self) -> str:
        return f"{self.full} full, {self.half} half, {self.low} low"


def read_collectors(frame: Frame, store: TemplateStore) -> Collectors:
    """Count the elixir collectors in view by how full their tank looks."""
    tpls = [store.get(f"collector_{look}") for look in LOOKS]
    region = clip_region(tpls[0].region, frame.size)
    area = crop(frame.bgr, region)
    scores = np.stack([cv2.matchTemplate(area, t.bgr, cv2.TM_CCOEFF_NORMED) for t in tpls])
    np.nan_to_num(scores, copy=False, nan=-1.0)
    best, look = scores.max(axis=0), scores.argmax(axis=0)
    w, h = tpls[0].size
    counts = [0] * len(LOOKS)
    spots = []
    for _ in range(MAX_COLLECTORS):
        _, score, _, (x, y) = cv2.minMaxLoc(best)
        which = look[y, x]
        if score < tpls[which].threshold:
            break
        counts[which] += 1
        spots.append((region[0] + x + w // 2, region[1] + y + h // 2, LOOKS[which]))
        best[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = -1.0
    return Collectors(*counts, tuple(spots))
