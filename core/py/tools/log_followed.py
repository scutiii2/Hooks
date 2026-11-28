"""PostToolUse hook: log only the invoked skill, never its arguments.

Claude Code has a Skill tool. Codex has none: it loads a skill by reading the skill's SKILL.md in a shell command, so
there the hook (`--host codex`, matcher Bash) logs each skill whose SKILL.md a command names.
"""
import json
import os
import re
import sys

# shortcut: a command that edits or searches a named SKILL.md counts too, and a skill loaded without a shell command
# is missed; upgrade when Codex gets a skill hook event.
SKILL_FILE = re.compile(r"""[^\s"'`;|,=()]*\bskills[\\/](?:[^\s"'`;|,=()*?]*[\\/])?SKILL\.md""")


def skill_name(path: str, cwd: str) -> str:
    """The catalog name of a skill file: its header's name, else its folder's."""
    try:
        with open(os.path.join(cwd, os.path.expanduser(path)), encoding="utf-8") as f:
            text = f.read()
        from hooks.skill_router.catalog import parse_frontmatter

        name = parse_frontmatter(text).get("name")
    except (OSError, UnicodeDecodeError, ImportError):
        name = None
    return name or os.path.basename(os.path.dirname(path.replace("\\", "/")))


def targets(payload: dict, codex: bool) -> list[str]:
    """The skills a tool call loaded."""
    if payload.get("tool_name") != ("Bash" if codex else "Skill"):
        return []
    value = payload.get("tool_input", {}).get("command" if codex else "skill")
    if not isinstance(value, str) or not value.strip():
        return []
    if not codex:
        return [value]
    cwd = payload.get("cwd") or "."
    return list(dict.fromkeys(skill_name(path, cwd) for path in SKILL_FILE.findall(value)))


def main():
    try:
        payload = json.load(sys.stdin)
        codex = sys.argv[1:] == ["--host", "codex"]
        for target in targets(payload, codex):
            from ..training_log import followed_log

            record = {"session_id": payload.get("session_id"), "tool": "Skill", "target": target}
            followed_log.append({**record, "host": "codex"} if codex else record)
    except Exception:
        pass  # A hook failure must never interrupt the agent.


if __name__ == "__main__":
    main()
