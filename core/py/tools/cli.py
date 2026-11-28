"""Pick a hook or tool by its short name. The web Home page runs the same names.

    python -m core.py.tools.cli                       menu: pick a number, then type the arguments
    python -m core.py.tools.cli list                  the short names
    python -m core.py.tools.cli skill_router status   same as: python -m hooks.skill_router.toggle status
    python -m core.py.tools.cli hooks.x.y arg         a full module path still works
"""
import subprocess
import sys

from ..paths import ROOT

# name: (python arguments, usage shown after the name, one-line purpose)
COMMANDS = {
    "skill_router": (["-m", "hooks.skill_router.toggle"], "on|off|status", "skill router switch and stats"),
    "skill_pick": (["-m", "hooks.skill_router.pick"], '"request text"', "ask the skill router once, no toggle needed"),
    "te_patch": (["hooks/token_economizer_patch/te_patch.py"], "status|apply|ensure|on|off|update|rebuild|refresh",
                 "TokenEconomizer plugin and our patch"),
    "source_of_truth": (["hooks/source_of_truth/source_of_truth.py"], "[project dir]",
                        "make AGENTS.md the one source for a project"),
    "report": (["-m", "core.py.tools.report"], "[--days N] [--split DATE] [--hook NAME]", "runs, speed and results per hook, before/after a date"),
    "doctor": (["-m", "core.py.tools.doctor"], "", "check that the hooks can run on this machine"),
    "web": (["-m", "core.py.tools.web"], "[--port 8765]", "web view of the logs"),
    "watch": (["-m", "core.py.tools.watch_decisions"], "[--last N]", "live decisions in the terminal"),
    "calibrate": (["-m", "core.py.tools.calibrate"], "[--since EPOCH]", "follow rate per confidence bucket"),
    "label": (["-m", "core.py.tools.label_review"], "skill", "review and correct logged predictions"),
    "claude_audit": (["-m", "core.py.claude_audit"], "[--source NAME] [--last N] [--show N]", "every claude CLI call made by these hooks and TokenEconomizer"),
    "export": (["-m", "core.py.tools.export_training_data"], "skill", "labeled data to training JSONL"),
    "settings": (["-m", "core.py.tools.manage_hooks"], "add|remove [--host claude|codex] [file]", "install or remove hooks in Claude settings or Codex hooks.json"),
    "router_opt": (["-m", "core.py.tools.router_opt"], "sample|label|review|tune|optimize|test|apply", "tune router floors and descriptions from labeled prompts"),
}


def resolve(argv: list[str]) -> list[str] | None:
    """Python arguments for `argv`, or None when argv is empty. Unknown names run as module paths."""
    if not argv:
        return None
    name, rest = argv[0], argv[1:]
    if name in COMMANDS:
        return COMMANDS[name][0] + rest
    if "." not in name:
        raise SystemExit(f"Unknown name '{name}'. Names:\n{listing()}")
    return ["-m", name, *rest]


def listing() -> str:
    width = max(map(len, COMMANDS))
    return "\n".join(f"  {name:<{width}}  {usage}\n  {'':<{width}}  {purpose}" for name, (_, usage, purpose) in COMMANDS.items())


def menu() -> list[str] | None:
    names = list(COMMANDS)
    for i, name in enumerate(names, 1):
        _, usage, purpose = COMMANDS[name]
        print(f"{i:>2}. {name:<16} {purpose}  {usage}")
    try:
        choice = input("\nNumber or name (Enter to quit): ").strip("﻿ \t")
        if not choice:
            return None
        name = names[int(choice) - 1] if choice.isdigit() and 0 < int(choice) <= len(names) else choice
        extra = input(f"Arguments for {name}: ").split()
    except (EOFError, KeyboardInterrupt):
        return None
    return resolve([name, *extra])


def main(argv: list[str]) -> int:
    if argv == ["list"] or argv == ["--help"]:
        print("cli <name> [args]\n" + listing())
        return 0
    args = resolve(argv) if argv else menu()
    if args is None:
        return 0
    return subprocess.call([sys.executable, *args], cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
