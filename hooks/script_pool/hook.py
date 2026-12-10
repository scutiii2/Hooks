"""Fail-open script pool hooks for Claude Code and Codex."""
import json
import os
import re
import sys
import time
from pathlib import Path

from core.py.hook_io import emit_tag, read_payload
from core.py.paths import ROOT
from core.py.runlog import log_run

from .store import EXTENSIONS, FIELDS, POOL_DIR, ScriptStore, format_match, read_header

FIND = Path(ROOT) / "hooks" / "script_pool" / "find.py"
SHELLS = {"Bash", "PowerShell"}
PATCH_PATH = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)
SHELL_WORD = re.compile(r'''(?:"[^"\r\n]*"|'[^'\r\n]*'|[;&|<>\r\n]|[^\s"';&|<>]+)''')
SHELL_OPERATORS = set(";&|<>\r\n")
EXIT_HEADER = re.compile(
    r"\A(?:Chunk ID: [^\r\n]+\r?\n)?(?:Wall time: [^\r\n]+\r?\n)?"
    r"(?:Process exited with code |Exit code:?\s+)(-?\d+)(?:\r?\n|$)",
)
INTERPRETERS = {
    "python": ".py", "python3": ".py", "pythonw": ".py", "py": ".py",
    "node": ".js", "sh": ".sh", "bash": ".sh",
    "powershell": ".ps1", "pwsh": ".ps1",
}


def _emit(event: str, lines: list[str]) -> None:
    if not lines:
        return
    if event == "UserPromptSubmit":
        emit_tag(*lines)
    else:
        print(json.dumps({
            "hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(lines)},
        }))


def _pool_path(word: str, cwd: Path, pool: Path) -> Path | None:
    if os.name == "nt" and re.match(r"^/[a-zA-Z]/", word):
        word = word[1] + ":" + word[2:]
    path = Path(os.path.abspath(cwd / word))
    if path.suffix.lower() in EXTENSIONS and path.parent == pool and not path.is_symlink():
        return path.resolve()
    return None


def _invoked_script(command: str, cwd: Path, pool: Path) -> Path | None:
    """Attribute status only when one literal script invocation owns the exit code."""
    tokens = SHELL_WORD.findall(command.strip())
    call_operator = tokens[:1] == ["&"]
    if call_operator:
        tokens.pop(0)
    if not tokens or any(token in SHELL_OPERATORS for token in tokens):
        return None
    program, *args = [token.strip("\"'") for token in tokens]
    suffix = INTERPRETERS.get(Path(program).name.lower().removesuffix(".exe"))
    if suffix:
        while args and (args[0] in ("-u", "-B", "--")
                        or args[0].lower() in ("-noprofile", "-noninteractive", "-file")):
            args.pop(0)
        if not args or Path(args[0]).suffix.lower() != suffix:
            return None
        program = args[0]
    elif not call_operator and "/" not in program and "\\" not in program:
        return None
    return _pool_path(program, cwd, pool)


def _run_status(payload: dict, host: str) -> bool | None:
    if payload.get("is_interrupt"):
        return None
    if payload["hook_event_name"] == "PostToolUseFailure":
        return False

    response = payload.get("tool_response")
    if isinstance(response, dict):
        for key in ("exit_code", "exitCode"):
            if type(response.get(key)) is int:
                return response[key] == 0
        for key in ("isError", "is_error"):
            if type(response.get(key)) is bool:
                return not response[key]
        if type(response.get("success")) is bool:
            return response["success"]
    if host == "claude":
        return True
    if isinstance(response, str) and (status := EXIT_HEADER.match(response)):
        return int(status[1]) == 0
    return None


def _write_feedback(store: ScriptStore, paths: set[Path]) -> list[str]:
    lines = []
    for path in sorted(paths):
        if not path.is_file() or path.is_symlink():
            continue
        header = read_header(path)
        missing = [field for field in FIELDS if field not in header]
        if missing:
            lines.append(f"{path.name} needs header fields in its first 15 lines: {', '.join(missing)}.")
        elif matches := store.similar(path.name, header):
            names = ", ".join(match.name for match in matches)
            lines.append(f"{path.name} may duplicate {names}. Extend an existing script if it fits.")
    return lines


def _post_tool(payload: dict, cwd: Path, host: str, store: ScriptStore) -> tuple[list[str], dict]:
    if payload.get("tool_target_is_remote") or not store.pool_dir.is_dir():
        return [], {"outcome": "skipped"}

    tool = payload.get("tool_name")
    inputs = payload.get("tool_input") or {}
    command = inputs.get("command") or ""
    raw_paths = []
    if tool in {"Write", "Edit", "MultiEdit"}:
        raw_paths = [inputs.get("file_path")]
    elif tool == "apply_patch":
        raw_paths = PATCH_PATH.findall(command)
    paths = {path for word in raw_paths if word
             and (path := _pool_path(word.rstrip("\r"), cwd, store.pool_dir))}

    record = {"outcome": "skipped"}
    if tool in SHELLS or paths:
        event = payload["hook_event_name"]
        if event == "PostToolUse" or tool in SHELLS:
            store.refresh()
            if tool in SHELLS:
                paths.update(store.pool_dir / name for name in store.changed_names)
            if paths:
                record = {"outcome": "refreshed", "changed": len(store.changed_names)}
        if tool in SHELLS and (path := _invoked_script(command, cwd, store.pool_dir)):
            ok = _run_status(payload, host)
            record.update(script=path.name)
            if ok is None:
                record["outcome"] = "status_unavailable"
            else:
                store.record(path.name, ok)
                record["outcome"] = "success" if ok else "failure"
    return _write_feedback(store, paths), record


def main() -> None:
    started = time.time()
    host = "codex" if sys.argv[1:] == ["--host", "codex"] else "claude"
    record = {"host": host}
    try:
        payload, prompt = read_payload()
        cwd = Path(payload.get("cwd") or Path.cwd())
        event = payload.get("hook_event_name")
        record.update(event=event, cwd=str(cwd))
        store = ScriptStore(POOL_DIR)
        if event == "SessionStart":
            store.refresh()
            _emit(event, [
                "Use a reusable script when you need 3 or more similar tool calls.",
                f'Search before writing one: python "{FIND}" <words>.',
                f'Save scripts in "{POOL_DIR}" with purpose, usage, tags, and keywords in the first 15 lines.',
                "Take paths as arguments. Never hardcode paths.",
                "Read-only by default. Require --apply for writes or deletes.",
                "Keep secrets and project data out of shared scripts.",
            ])
            record["outcome"] = "injected_rules"
        elif event == "UserPromptSubmit":
            matches = store.search(prompt, cwd)
            _emit(event, [format_match(match) for match in matches])
            record.update(outcome="matched" if matches else "no_match", matches=len(matches))
        elif event in {"PostToolUse", "PostToolUseFailure"}:
            lines, result = _post_tool(payload, cwd, host, store)
            _emit(event, lines)
            record.update(result)
        else:
            record["outcome"] = "skipped"
    except Exception as error:
        record.update(outcome="error", error=f"{type(error).__name__}: {error}"[:200])
    if record["outcome"] != "skipped":
        log_run("script_pool", record, started)


if __name__ == "__main__":
    main()
