"""Shared script pool: temp pool, no real hooks, logs or network."""
import io
import json
import sys

import pytest

from hooks.script_pool import hook, store
from hooks.script_pool.store import ScriptStore


@pytest.fixture(autouse=True)
def quiet_log(monkeypatch):
    monkeypatch.setattr(store, "log_run", lambda *a: None)
    monkeypatch.setattr(hook, "log_run", lambda *a: None)


def _script(pool, name, purpose, keywords, tags="any"):
    pool.mkdir(exist_ok=True)
    path = pool / name
    path.write_text(f'"""\npurpose: {purpose}\nusage: python {name} DIR\ntags: {tags}\nkeywords: {keywords}\n"""\n',
                    encoding="utf-8")
    return path


def _names(matches):
    return [m.name for m in matches]


def test_search_stems_synonyms_and_ignores_unrelated_text(tmp_path):
    pool = tmp_path / "pool"
    _script(pool, "dups.py", "List duplicate photos", "duplicate, photos, hashes")
    s = ScriptStore(pool)
    assert _names(s.search("dedupe photo", tmp_path)) == ["dups.py"]
    assert s.search("deploy the website", tmp_path) == []
    assert s.search('"unbalanced AND ( NEAR *', tmp_path) == []
    # one shared word is enough for a short query, not for a long prompt
    assert s.search("invoice photos tonight kitchen garden", tmp_path) == []
    assert _names(s.search("remove duplicate photos from kitchen garden", tmp_path)) == ["dups.py"]


def test_common_words_do_not_match_or_flag_duplicates(tmp_path):
    pool = tmp_path / "pool"
    _script(pool, "dups.py", "List duplicate files in a folder. Read-only.", "duplicate, hash, copies")
    s = ScriptStore(pool)
    assert s.search("folders missing readme", tmp_path) == []  # "folder" alone is not a reason to match
    other = {"purpose": "List sub-folders with no README. Read-only.", "keywords": "readme, missing, audit"}
    assert s.similar("readme.py", other) == []  # shared filler words are not a duplicate
    same = {"purpose": "x", "keywords": "duplicate, hash, copies"}
    assert _names(s.similar("copies.py", same)) == ["dups.py"]  # shared keywords are


def test_tags_filter_by_project(tmp_path):
    pool = tmp_path / "pool"
    _script(pool, "locks.py", "Check lockfile", "lockfile", tags="pnpm")
    web = tmp_path / "web"
    web.mkdir()
    (web / "pnpm-lock.yaml").write_text("")
    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    s = ScriptStore(pool)
    assert _names(s.search("lockfile", web)) == ["locks.py"]
    assert s.search("lockfile", plain) == []


def test_failures_rank_lower_and_deleted_or_corrupt_index_recovers(tmp_path):
    pool = tmp_path / "pool"
    for name in ("a.py", "b.py"):
        _script(pool, name, "Count ports", "ports")
    s = ScriptStore(pool)
    assert s.refresh() == 2 and s.refresh() == 0
    s.record("a.py", False)
    s.record("b.py", True)
    assert _names(s.search("ports", tmp_path))[0] == "b.py"
    (pool / "a.py").unlink()
    assert s.refresh() == 1
    s.index.write_bytes(b"not a database" * 100)
    assert _names(s.search("ports", tmp_path)) == ["b.py"]


def _run_hook(monkeypatch, capsys, payload):
    monkeypatch.setattr(sys, "argv", ["hook.py"])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()), encoding="utf-8"))
    hook.main()
    return capsys.readouterr().out


def test_hook_events(tmp_path, monkeypatch, capsys):
    pool = (tmp_path / "pool").resolve()
    monkeypatch.setattr(hook, "POOL_DIR", pool)
    path = _script(pool, "ports.py", "Count ports", "ports, listeners")
    base = {"cwd": str(tmp_path), "session_id": "s"}

    assert "3 or more" in _run_hook(monkeypatch, capsys, base | {"hook_event_name": "SessionStart"})
    assert "ports.py" in _run_hook(monkeypatch, capsys, base | {"hook_event_name": "UserPromptSubmit", "prompt": "list ports"})

    bare = pool / "bare.py"
    bare.write_text("print(1)\n")
    out = _run_hook(monkeypatch, capsys, base | {"hook_event_name": "PostToolUse", "tool_name": "Write",
                                                 "tool_input": {"file_path": str(bare)}})
    assert "needs header fields" in out

    ran = base | {"tool_name": "Bash", "tool_input": {"command": f'python "{path.as_posix()}" .'}}
    _run_hook(monkeypatch, capsys, ran | {"hook_event_name": "PostToolUse", "tool_response": {}})
    _run_hook(monkeypatch, capsys, ran | {"hook_event_name": "PostToolUseFailure"})
    import sqlite3
    with sqlite3.connect(pool / "index.db") as db:
        assert db.execute("SELECT successes, failures FROM scripts WHERE name='ports.py'").fetchone() == (1, 1)
