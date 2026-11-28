"""Stage 1: per-skill floors from logged confidence. Chosen on train, kept only if selection improves."""
from collections import Counter

from .scoring import Floors, score

STEP = 5
TOP = 95
MIN_SUPPORT = 5


def _points(items: list, floors: Floors) -> float:
    return round(score(items, floors).points, 9)  # rounding keeps float noise from breaking ties


def tune(train: list, selection: list, floors: Floors) -> Floors:
    support = Counter(o.skill for o in train if o.skill != "none" and o.confidence >= floors.base)
    proposals = []
    for skill, count in sorted(support.items()):
        if count < MIN_SUPPORT:
            continue
        current = floors.for_skill(skill)
        candidates = sorted({current, *range(floors.base, TOP + 1, STEP)})
        best = max(candidates, key=lambda v: (_points(train, floors.with_floor(skill, v)), -abs(v - current)))
        gain = _points(train, floors.with_floor(skill, best)) - _points(train, floors)
        if gain > 0:
            proposals.append((gain, skill, best))
    accepted = floors
    for _, skill, value in sorted(proposals, key=lambda p: (-p[0], p[1])):
        trial = accepted.with_floor(skill, value)
        if _points(selection, trial) > _points(selection, accepted):
            accepted = trial
    return accepted
