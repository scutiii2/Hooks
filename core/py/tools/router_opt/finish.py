"""Score the untouched test set once, and write an accepted proposal into the live config."""
import difflib
import json
import os
import shutil
import time

from .optimize import apply_overrides
from .scoring import accepted, outcomes, score, suggestion
from .store import OptError, write_json


def run_test(store, rows: list, user_labels: dict, replayer, catalog: list, current: tuple, proposed: tuple,
             again: bool = False, out=print):
    used = os.path.exists(store.report_path)
    if used and not again:
        raise OptError("The test already ran. --again repeats it, but the test set is then no longer clean.")
    test = [r for r in rows if r["split"] == "test"]
    if not test or any(r["id"] not in user_labels for r in test):
        raise OptError("The test set is not fully labeled. Run: router_opt label user")
    report, picks = {"clean": not used}, {}
    for name, (floors, overrides) in (("current", current), ("proposed", proposed)):
        results = replayer.run(test, apply_overrides(catalog, overrides))
        result = score(outcomes(test, user_labels, results), floors)
        report[name] = {"score": result.points, "precision": result.precision, "recall": result.recall}
        picks[name] = {i: suggestion(r["skill"], r["confidence"], floors) for i, r in results.items()}
        out(f"{name:<9} score {result.points:+.3f}  precision {result.precision:.0%}  "
            f"recall {result.recall:.0%}  rows {result.rows}")
    for row in test:
        before, after = picks["current"][row["id"]], picks["proposed"][row["id"]]
        if before != after:
            expected = " or ".join(sorted(accepted(user_labels[row["id"]])))
            out(f"\n{row['text']}\n  expected {expected}: {before} -> {after}")
    write_json(store.report_path, report)


def apply_proposal(store, config_path: str, ask=input, out=print) -> bool:
    proposal = store.proposal()
    # Descriptions are per host (the catalogs differ); the floors are one map the router uses for both.
    key = "description_overrides" if store.host == "claude" else f"{store.host}_description_overrides"
    with open(config_path, encoding="utf-8") as f:
        before = json.load(f)
    after = {**before, "skill_min_confidence": proposal["skill_min_confidence"],
             key: proposal["description_overrides"]}

    def lines(data):
        return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").splitlines(keepends=True)

    diff = "".join(difflib.unified_diff(lines(before), lines(after), "config.json", "config.json (proposed)"))
    if not diff:
        out("No change.")
        return False
    out(diff)
    if before.get("skill_min_confidence") != after["skill_min_confidence"]:
        out("Note: confidence floors are shared, so this changes suggestions in both Claude and Codex.")
    if ask("Write config.json? [y/N] ").strip().lower() != "y":
        out("Nothing written.")
        return False
    os.makedirs(store.data, exist_ok=True)
    backup = os.path.join(store.data, f"config.{time.time_ns()}.json")
    shutil.copy2(config_path, backup)
    write_json(config_path, after)
    out(f"Written. Backup: {backup}")
    return True
