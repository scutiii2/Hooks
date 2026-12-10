"""Find shared scripts without loading a hook or calling a model."""
import argparse
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.py.privacy import is_private
from core.py.runlog import log_run
from hooks.script_pool.store import POOL_DIR, ScriptStore, format_match, search_words


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("words", nargs="+")
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")  # a header may hold characters the console cannot
    if args.limit < 1:
        parser.error("--limit must be positive")

    started = time.time()
    text = " ".join(args.words)
    record = {"event": "find", "cwd": str(args.cwd)}
    try:
        matches = ScriptStore(POOL_DIR).search(text, args.cwd, args.limit)
        if matches:
            for match in matches:
                print(format_match(match))
            return
        record["outcome"] = "no_match"
        if not is_private(text, str(args.cwd)):
            record["words"] = search_words(text)
    except Exception as error:
        record.update(outcome="error", error=f"{type(error).__name__}: {error}"[:200])
    log_run("script_pool", record, started)


if __name__ == "__main__":
    main()
