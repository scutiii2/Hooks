"""Offline assert-based tests; also runnable without pytest."""
import contextlib
import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch


def test_followed_payloads():
    from core.py import training_log
    from core.py.tools import log_followed

    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
        path = Path(tmp) / "followed.jsonl"
        with patch.object(training_log.followed_log, "path", str(path)):
            for tool, field in [("Skill", "skill"), ("Agent", "subagent_type")]:
                payload = {"session_id": "s1", "tool_name": tool,
                           "tool_input": {field: "loop", "prompt": "private text"}}
                with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(io.StringIO()) as out:
                    log_followed.main()
                assert out.getvalue() == ""
            with patch("sys.stdin", io.StringIO('{"tool_name":"Skill","tool_input":{"skill":"loop"}}')):
                log_followed.main()
            for raw in ['bad json', 'null', '[]', '{}', '{"tool_name":"Skill","tool_input":null}',
                        '{"tool_name":"Skill","tool_input":{"skill":42}}',
                        '{"tool_name":"Bash","tool_input":{"skill":"loop"}}']:
                with patch("sys.stdin", io.StringIO(raw)):
                    log_followed.main()
        records = [json.loads(line) for line in path.read_text().splitlines()]
        assert len(records) == 2
        assert records[-1]["session_id"] is None
        assert [r["tool"] for r in records] == ["Skill", "Skill"]
        for record in records:
            assert set(record) == {"timestamp", "session_id", "tool", "target"}
            assert record["target"] == "loop"
            assert isinstance(record["timestamp"], (float, int))
        # Write errors also fail open.
        with patch.object(training_log.followed_log, "path", tmp), patch("sys.stdin", io.StringIO(json.dumps(payload))):
            log_followed.main()


def test_codex_logs_each_skill_file_a_command_reads(tmp_path):
    from core.py import training_log
    from core.py.tools import log_followed

    named = tmp_path / ".agents" / "skills" / "folder-name"
    named.mkdir(parents=True)
    (named / "SKILL.md").write_text("---\nname: header-name\n---\n", encoding="utf-8")
    command = ("Get-Content .agents/skills/folder-name/SKILL.md; "
               "cat 'C:\\gone\\plugins\\cache\\m\\p\\1.0\\skills\\other\\SKILL.md'; cat .agents/skills/folder-name/SKILL.md")
    payload = {"session_id": "s", "tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": command}}
    path = tmp_path / "followed.jsonl"
    with patch.object(training_log.followed_log, "path", str(path)), \
            patch("sys.argv", ["log_followed.py", "--host", "codex"]):
        for body in [payload, {**payload, "tool_input": {"command": "rg x .agents/skills/*/SKILL.md"}},
                     {**payload, "tool_name": "Skill"}]:
            with patch("sys.stdin", io.StringIO(json.dumps(body))):
                log_followed.main()
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["target"], r["host"], r["tool"]) for r in records] == [
        ("header-name", "codex", "Skill"), ("other", "codex", "Skill")]


def test_manage_hooks_idempotence():
    from core.py.tools import manage_hooks

    other = {"type": "command", "command": "other", "args": []}
    original = {"keep": True, "hooks": {
        "UserPromptSubmit": [{"matcher": "*", "hooks": [other]}],
        "PostToolUse": [{"matcher": "Skill", "hooks": [other]},
                        {"matcher": "Bash", "hooks": [other]}]}}
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp, contextlib.redirect_stdout(io.StringIO()):
        path = Path(tmp) / "settings.json"
        manage_hooks.remove(str(path))
        assert not path.exists()
        path.write_text(json.dumps(original))
        manage_hooks.add(str(path))
        added = json.loads(path.read_text())
        follow = added["hooks"]["PostToolUse"][0]["hooks"]
        assert follow == [other, {"type": "command", "command": manage_hooks.PYTHON_EXE,
                                  "args": [manage_hooks.RUN_HOOK, "core.py.tools.log_followed"], "timeout": 5}]
        assert len(added["hooks"]["UserPromptSubmit"][0]["hooks"]) == 3  # other + skill_router + script_pool
        manage_hooks.add(str(path))
        assert json.loads(path.read_text()) == added
        manage_hooks.remove(str(path))
        assert json.loads(path.read_text()) == original
        manage_hooks.remove(str(path))
        assert json.loads(path.read_text()) == original
        path.write_text('{}')
        manage_hooks.add(str(path))
        manage_hooks.remove(str(path))
        assert json.loads(path.read_text()) == {}


def test_follow_matching():
    from core.py.tools.watch_decisions import is_followed, format_record, GREEN, YELLOW

    skill = {"router": "SKILL", "session_id": "s1", "timestamp": 1000,
             "decision": "use", "predicted_skill": "loop"}
    action = {"router": "FOLLOW", "session_id": "s1", "timestamp": 1010,
              "tool": "Skill", "target": "loop"}
    decisions = [skill]
    assert is_followed(action, decisions)
    assert is_followed({**action, "timestamp": 1300}, decisions)
    for changes in [{"target": "other"}, {"session_id": "s2"}, {"session_id": None},
                    {"timestamp": 1300.01}, {"timestamp": 999}]:
        assert not is_followed({**action, **changes}, decisions)
    assert not is_followed(action, [{**skill, "decision": "fallback"}])
    assert not is_followed({**action, "session_id": None}, [{**skill, "session_id": None}])
    # A newer, different suggestion does not hide the older one the action followed.
    assert is_followed(action, decisions + [{**skill, "timestamp": 1005, "predicted_skill": "other"}])
    assert not is_followed({**action, "target": "third"}, decisions + [{**skill, "timestamp": 1005, "predicted_skill": "other"}])
    assert is_followed(action, decisions + [{**skill, "timestamp": 1005, "decision": "fallback"}])
    assert not is_followed({**action, "tool": "Agent", "target": "loop"}, decisions)
    assert GREEN + "followed" in format_record(action, 120, decisions)
    assert YELLOW + "unprompted" in format_record({**action, "target": "other"}, 120, decisions)


def test_decision_hooks_session_ids():
    from core.py import training_log, provider
    from hooks.skill_router import hook as skill_hook, state as skill_state, picker

    # Replace only classifier calls and file paths; run real stats and JSONL writes.
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
        for label, hook, state, log in [
            ("skill", skill_hook, skill_state, training_log.skill_router_log),
        ]:
            path = Path(tmp) / f"{label}.jsonl"
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(state, "is_enabled", return_value=True))
                stack.enter_context(patch.object(state._stats, "path", str(Path(tmp) / f"{label}_stats.json")))
                Path(state._stats.path).write_text(json.dumps(state._stats.defaults))
                stack.enter_context(patch.object(log, "path", str(path)))
                stack.enter_context(patch.object(provider, "get_threshold", return_value=25))
                stack.enter_context(patch.object(picker, "choose", return_value={
                    "skill": "loop", "decision": "use", "confidence": 90, "provider": "jev", "error": None}))
                for extra in [{"session_id": "s1"}, {}]:
                    payload = {"prompt": "write a full report comparing database designs", **extra}
                    with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(io.StringIO()) as out:
                        try:
                            hook.main()
                        except SystemExit as exit:
                            assert exit.code == 0
                    assert json.loads(out.getvalue())["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
            records = [json.loads(line) for line in path.read_text().splitlines()]
            assert [r["session_id"] for r in records] == ["s1", None]


def test_legacy_stats():
    from hooks.skill_router.state import SkillRouterStats

    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
        skill = SkillRouterStats()
        skill.path = str(Path(tmp) / "skill.json")
        Path(skill.path).write_text(json.dumps({**skill.defaults, "jev_cost_usd": 1.25}))
        skill.record("use")
        assert skill.read()["used"] == 1


def test_pending_followed_and_expiry():
    from core.py.tools.watch_decisions import PendingDecisions

    now = [1000]
    pending = PendingDecisions(clock=lambda: now[0])
    skill = {"router": "SKILL", "session_id": "s1", "timestamp": 1000,
             "decision": "use", "predicted_skill": "loop"}
    action = {"session_id": "s1", "timestamp": 1010, "tool": "Skill", "target": "loop"}
    pending.add(skill)
    pending.resolve(action)
    assert pending.expired(1091) == []

    pending.add(skill)
    now[0] = 1089.99
    assert pending.expired() == []
    now[0] = 1090
    assert pending.expired() == [skill]
    assert pending.expired(1200) == []


def test_pending_rejects_unmatched_actions_and_null_sessions():
    from core.py.tools.watch_decisions import PendingDecisions

    skill = {"router": "SKILL", "session_id": "s1", "timestamp": 1000,
             "decision": "use", "predicted_skill": "loop"}
    action = {"session_id": "s1", "timestamp": 1010, "tool": "Skill", "target": "loop"}
    for changes in [{"target": "other"}, {"session_id": "s2"}, {"timestamp": 1300.01},
                    {"timestamp": 999}, {"tool": "Agent"}]:
        pending = PendingDecisions()
        pending.add(skill)
        pending.resolve({**action, **changes})
        assert pending.expired(1400) == [skill]
    pending = PendingDecisions()
    for decision in [{**skill, "session_id": None}, {k: v for k, v in skill.items() if k != "session_id"},
                     {**skill, "decision": "fallback"}]:
        pending.add(decision)
    assert pending.expired(1400) == []


def test_pending_older_decision():
    from core.py.tools.watch_decisions import PendingDecisions, is_followed

    old = {"router": "SKILL", "session_id": "s1", "timestamp": 1000,
           "decision": "use", "predicted_skill": "loop"}
    new = {**old, "timestamp": 1005, "predicted_skill": "other"}
    action = {"tool": "Skill", "target": "loop", "session_id": "s1", "timestamp": 1010}
    pending = PendingDecisions()
    pending.add(new)
    pending.add(old)
    pending.resolve(action)
    # The action satisfies the older suggestion; the newer unrelated one stays pending and expires.
    assert pending.expired(1100) == [new]
    # Expiry never changes normal late FOLLOW matching.
    assert is_followed(action, [old])
    assert is_followed(action, [old, new])

    # Two suggestions for the same target: one action settles only the oldest.
    twin = {**old, "timestamp": 1005}
    pending = PendingDecisions()
    pending.add(twin)
    pending.add(old)
    pending.resolve(action)
    assert pending.expired(1100) == [twin]


def test_ignored_format():
    from core.py.tools.watch_decisions import format_ignored, RED

    decision = {"router": "SKILL", "session_id": "s1", "timestamp": 1000,
                "decision": "use", "predicted_skill": "loop", "input_text": "long prompt " * 30}
    line = format_ignored(decision, 120)
    assert RED + "ignored?" in line
    assert "SKILL jev use loop -> Skill(loop)" in line
    assert "no action in 90s" in line
    assert '..."' in line


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"PASS {name}")
