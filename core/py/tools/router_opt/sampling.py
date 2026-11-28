"""Pick prompts from the decision log: split by session, stratify, and weight back to real traffic."""
import random

from ...hook_io import skip_reason
from .scoring import Floors

SIZES = {"train": 200, "selection": 100, "test": 60}
TEST_SHARE = 0.2
NEAR_FROM = 30


def canonical(name: str, names: set) -> str:
    """Map a bare skill name to its single `plugin:name` twin, as the picker does."""
    if name in names or name == "none":
        return name
    twins = [n for n in names if n.endswith(":" + name)]
    return twins[0] if len(twins) == 1 else name


def eligible(log_rows: list[dict], names: set, max_chars: int, host: str = "claude") -> list[dict]:
    """One host's rows that the hook would still send, one per prompt text (the latest wins)."""
    latest = {}
    for row in sorted(log_rows, key=lambda r: r["timestamp"]):
        text = row.get("input_text") or ""
        if row.get("host", "claude") != host or skip_reason(text, "", max_chars):
            continue
        latest[text] = {
            "id": row["timestamp"],
            "session": row.get("session_id") or f"row-{row['timestamp']}",
            "text": text,
            "predicted": canonical(row.get("predicted_skill") or "none", names),
            "confidence": int(row.get("confidence") or 0),
            "decision": row.get("decision"),
        }
    return list(latest.values())


def split_sessions(rows: list[dict], rng: random.Random) -> dict:
    """{session: split}. The newest sessions test; older ones go 2/3 train, 1/3 selection."""
    first = {}
    for row in rows:
        first[row["session"]] = min(first.get(row["session"], row["id"]), row["id"])
    ordered = sorted(first, key=first.get)
    cut = len(ordered) - max(1, round(len(ordered) * TEST_SHARE))
    older, newest = ordered[:cut], ordered[cut:]
    rng.shuffle(older)
    train_end = round(len(older) * 2 / 3)
    return {**{s: "train" for s in older[:train_end]},
            **{s: "selection" for s in older[train_end:]},
            **{s: "test" for s in newest}}


def _row(row: dict, split: str, stratum: str, weight: float) -> dict:
    kept = {k: v for k, v in row.items() if k != "decision"}
    return {**kept, "split": split, "stratum": stratum, "weight": weight}


def stratified(pool: list[dict], split: str, size: int, floors: Floors, rng: random.Random) -> list[dict]:
    """About a third each of `use`, near-threshold and the rest; the rest fills any shortfall."""
    strata = {"use": [], "near": [], "rest": []}
    for row in pool:
        if row["decision"] == "use":
            strata["use"].append(row)
        elif NEAR_FROM <= row["confidence"] < floors.for_skill(row["predicted"]):
            strata["near"].append(row)
        else:
            strata["rest"].append(row)
    taken = {name: rng.sample(strata[name], min(size // 3, len(strata[name]))) for name in ("use", "near")}
    left = size - sum(map(len, taken.values()))
    taken["rest"] = rng.sample(strata["rest"], min(left, len(strata["rest"])))
    return [_row(row, split, name, len(strata[name]) / len(rows))
            for name, rows in taken.items() for row in rows]


def build_sample(log_rows: list[dict], names: set, floors: Floors, max_chars: int, seed: int = 0,
                 host: str = "claude") -> list[dict]:
    rng = random.Random(seed)
    rows = eligible(log_rows, names, max_chars, host)
    if not rows:
        return []
    splits = split_sessions(rows, rng)
    pools = {split: [r for r in rows if splits[r["session"]] == split] for split in SIZES}
    sample = []
    for split in ("train", "selection"):
        sample += stratified(pools[split], split, SIZES[split], floors, rng)
    test = rng.sample(pools["test"], min(SIZES["test"], len(pools["test"])))
    return sample + [_row(r, "test", "random", 1.0) for r in test]
