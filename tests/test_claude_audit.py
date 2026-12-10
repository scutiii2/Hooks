"""The shared record of `claude` CLI calls: offline, temp folders, no real CLI."""
import json
import os
import subprocess
import threading

import pytest

from core.py import claude_audit
from core.py.claude_audit import AuditError, AuditLog


def _log(tmp_path):
    return AuditLog(str(tmp_path / "calls.jsonl"))


def test_run_records_call_and_result_without_secrets(tmp_path):
    log = _log(tmp_path)
    body = json.dumps({"result": "hi", "total_cost_usd": 0.5, "modelUsage": {"m": {}}, "usage": {"input_tokens": 3}})

    def runner(argv, **kwargs):
        assert log.calls()[0]["input"] == "ask" and "ok" not in log.calls()[0]  # recorded before it runs
        return subprocess.CompletedProcess(argv, 0, body.encode(), b"warn")

    env = {"ANTHROPIC_API_KEY": "sk-very-secret", "CLAUDE_CODE_SESSION_ID": "s1", "TE_SIDECALL": "1"}
    claude_audit.run(["claude", "-p"], source="x", purpose="p", runner=runner, log=log, input="ask", env=env, timeout=5)
    call = log.calls()[0]
    assert call["ok"] and call["output"] == body and call["stderr"] == "warn" and call["cost_usd"] == 0.5
    assert call["api_key_set"] and call["parent_session"] == "s1" and call["te_sidecall"] and call["timeout_s"] == 5
    assert "sk-very-secret" not in (tmp_path / "calls.jsonl").read_text(encoding="utf-8")


def test_failure_and_timeout_stay_visible(tmp_path):
    log = _log(tmp_path)

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1, output=b"partial")

    with pytest.raises(subprocess.TimeoutExpired):
        claude_audit.run(["claude"], source="x", purpose="p", runner=slow, log=log)
    claude_audit.run(["claude"], source="x", purpose="q", log=log,
                     runner=lambda a, **k: subprocess.CompletedProcess(a, 3, "", "boom"))
    claude_audit.begin(["claude"], source="x", purpose="killed", log=log)
    first, second, third = log.calls()
    assert first["ok"] is False and first["output"] == "partial" and "TimeoutExpired" in first["error"]
    assert second["ok"] is False and second["returncode"] == 3 and "ok" not in third


def test_unwritable_log_means_the_call_does_not_run(tmp_path):
    (tmp_path / "file").write_text("x", encoding="utf-8")
    log = AuditLog(str(tmp_path / "file" / "calls.jsonl"))
    with pytest.raises(AuditError):
        claude_audit.run(["claude"], source="x", purpose="p", log=log, runner=lambda *a, **k: pytest.fail("ran"))


def test_parallel_writers_never_tear_lines_and_stale_lock_is_taken_over(tmp_path, monkeypatch):
    log = _log(tmp_path)
    monkeypatch.setattr(claude_audit, "LOCK_STALE_S", 0.0)
    (tmp_path / "calls.jsonl.lock").write_text("", encoding="utf-8")
    log.append({"call_id": "first"})
    monkeypatch.setattr(claude_audit, "LOCK_STALE_S", 30.0)
    threads = [threading.Thread(target=log.append, args=({"call_id": str(i), "input": "y" * 200_000},))
               for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(log.calls()) == 13


def test_viewer_lists_filters_and_shows_one_call(tmp_path, capsys):
    log = _log(tmp_path)
    for source in ("a", "b"):
        claude_audit.begin(["claude"], source=source, purpose="p", input=f"secret {source}", log=log).end(0, "out")
    claude_audit.main(["--source", "b"], log)
    listed = capsys.readouterr().out
    assert "Calls 1," in listed and "   2  " in listed and "secret" not in listed
    claude_audit.main(["--show", "2"], log)
    assert "secret b" in capsys.readouterr().out
    assert claude_audit.main(["--show", "9"], log) == 1


def test_codex_call_keeps_prompt_out_of_the_command_and_reads_events(tmp_path, monkeypatch):
    log = _log(tmp_path)
    events = "\n".join(json.dumps(e) for e in (
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}},
        {"type": "turn.completed", "usage": {"input_tokens": 7}}))
    prompt = "judge this\n" + "x" * 300
    env = {"OPENAI_API_KEY": "sk-secret", "OPENAI_BASE_URL": "https://proxy.example/v1"}
    claude_audit.run(["C:/bin/codex.exe", "exec", "--json", "-m", "gpt-x", prompt], source="s", purpose="p", log=log,
                     env=env, runner=lambda a, **k: subprocess.CompletedProcess(a, 0, events, ""))
    call = log.calls()[0]
    assert call["program"] == "codex" and call["input"] == prompt and call["argv"][-1] == "<in input>"
    assert call["ok"] and call["usage"] == {"input_tokens": 7} and call["models"] == ["gpt-x"]
    assert call["cli_session"] == "t1" and call["endpoint"] == "proxy.example" and call["api_key_set"]
    assert "sk-secret" not in (tmp_path / "calls.jsonl").read_text(encoding="utf-8")
    claude_audit.run(["node", "codex.js", "features", "list"], source="s", purpose="q", log=log, program="codex",
                     runner=lambda a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    assert log.calls()[1]["program"] == "codex" and log.calls()[1]["endpoint"] == "default"


def test_failed_codex_turn_is_not_ok(tmp_path):
    log = _log(tmp_path)
    claude_audit.run(["codex", "exec", "--json", "hi"], source="s", purpose="p", log=log,
                     runner=lambda a, **k: subprocess.CompletedProcess(a, 0, json.dumps({"type": "turn.failed"}), ""))
    assert log.calls()[0]["ok"] is False


def test_short_codex_prompt_is_stored_as_input_like_a_claude_one(tmp_path):
    log = _log(tmp_path)
    claude_audit.begin(["codex", "exec", "--json", "-s", "read-only", "say OK"], source="s", purpose="p", log=log)
    claude_audit.begin(["codex", "features", "list"], source="s", purpose="q", log=log)
    first, second = log.calls()
    assert first["input"] == "say OK" and first["argv"][-1] == "<in input>" and first["input_chars"] == 6
    assert second["input"] is None and second["argv"] == ["codex", "features", "list"]


@pytest.mark.skipif(os.name != "nt", reason="console windows are a Windows matter")
def test_captured_call_opens_no_window(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(claude_audit.subprocess, "run", fake_run)
    claude_audit.run(["claude", "--help"], source="t", purpose="t", runner=fake_run, capture_output=True,
                     log=claude_audit.AuditLog(str(tmp_path / "calls.jsonl")))
    assert seen["creationflags"] == subprocess.CREATE_NO_WINDOW
