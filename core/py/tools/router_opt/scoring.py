"""The one measure every gate uses: +1 correct suggestion, -2 wrong one, 0 none (weighted mean)."""
from dataclasses import dataclass, field

CORRECT_POINTS = 1
WRONG_POINTS = -2


@dataclass(frozen=True)
class Floors:
    """Confidence a suggestion must reach: max(global threshold, per-skill floor)."""

    base: int
    per_skill: dict = field(default_factory=dict)

    def for_skill(self, skill: str) -> int:
        return max(self.base, self.per_skill.get(skill, 0))

    def with_floor(self, skill: str, value: int) -> "Floors":
        per_skill = {k: v for k, v in self.per_skill.items() if k != skill}
        if value > self.base:
            per_skill[skill] = value
        return Floors(self.base, per_skill)


def accepted(gold: str | list) -> set:
    """A label is one skill (or "none"), or a list of skills that would each be right."""
    return {gold} if isinstance(gold, str) else set(gold)


@dataclass(frozen=True)
class Outcome:
    gold: str | list
    skill: str
    confidence: int
    weight: float = 1.0


@dataclass(frozen=True)
class Score:
    points: float
    precision: float
    recall: float
    rows: int


def suggestion(skill: str, confidence: int, floors: Floors) -> str:
    """The skill the router would suggest, or "none"."""
    return skill if skill != "none" and confidence >= floors.for_skill(skill) else "none"


def score(outcomes: list[Outcome], floors: Floors) -> Score:
    total = points = suggested = correct = wanted = 0.0
    for item in outcomes:
        picked = suggestion(item.skill, item.confidence, floors)
        total += item.weight
        wanted += item.weight if accepted(item.gold) != {"none"} else 0
        if picked == "none":
            continue
        suggested += item.weight
        hit = picked in accepted(item.gold)
        correct += item.weight if hit else 0
        points += item.weight * (CORRECT_POINTS if hit else WRONG_POINTS)
    return Score(points / total if total else 0.0, correct / suggested if suggested else 0.0,
                 correct / wanted if wanted else 0.0, len(outcomes))


def outcomes(rows: list[dict], labels: dict, results: dict | None = None) -> list[Outcome]:
    """Labeled rows as outcomes. Without `results`, the logged prediction is used."""
    found = []
    for row in rows:
        if row["id"] not in labels:
            continue
        got = results[row["id"]] if results is not None else \
            {"skill": row["predicted"], "confidence": row["confidence"]}
        found.append(Outcome(labels[row["id"]], got["skill"], got["confidence"], row["weight"]))
    return found
