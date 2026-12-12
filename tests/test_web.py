"""The log web view: path safety, host check, prompt hiding, followed status."""
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from core.py.tools import web


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "DATA", str(tmp_path))
    monkeypatch.setattr(web.followed_log, "path", str(tmp_path / "core" / "followed.jsonl"))
    for hook in ("skill_router", "core"):
        (tmp_path / hook).mkdir()
    return tmp_path


def _write(path, *records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def test_resolve_rejects_anything_but_a_log_under_data(data):
    _write(data / "skill_router" / "runs.jsonl", {"timestamp": 1})
    (data / "secret.txt").write_text("x")
    assert web.resolve("skill_router/runs.jsonl")
    for bad in ["../secret.txt", "skill_router/../secret.txt", "skill_router/runs.json", "/etc/passwd",
                "skill_router/missing.jsonl", "runs.jsonl", ""]:
        assert web.resolve(bad) is None, bad


def test_list_logs_and_tail_skip_partial_lines(data):
    path = data / "skill_router" / "runs.jsonl"
    path.write_text('{"timestamp": 1}\n{"timestamp": 2}\n{"timesta', encoding="utf-8")
    assert web.list_logs() == [{"file": "skill_router/runs.jsonl", "size": path.stat().st_size, "modified": path.stat().st_mtime}]
    assert [r["timestamp"] for r in web.tail(str(path), 10)] == [1, 2]
    assert [r["timestamp"] for r in web.tail(str(path), 1)] == [2]


def test_prompts_hidden_unless_asked(data):
    _write(data / "skill_router" / "decisions.jsonl", {"timestamp": 1, "input_text": "private words"})
    assert web.read_log("skill_router/decisions.jsonl", 10, False)[0]["input_text"] == "(hidden)"
    assert web.read_log("skill_router/decisions.jsonl", 10, True)[0]["input_text"] == "private words"
    assert web.read_log("skill_router/nope.jsonl", 10, False) is None


def test_decision_status_followed_pending_ignored(data):
    now = time.time()
    use = {"decision": "use", "session_id": "s", "predicted_skill": "loop"}
    _write(data / "skill_router" / "decisions.jsonl",
           {**use, "timestamp": now - 200}, {**use, "timestamp": now - 100}, {**use, "timestamp": now - 5},
           {"timestamp": now - 1, "decision": "fallback", "session_id": "s"})
    _write(data / "core" / "followed.jsonl",
           {"timestamp": now - 190, "session_id": "s", "tool": "Skill", "target": "loop"})
    status = [r.get("status") for r in web.read_log("skill_router/decisions.jsonl", 10, False)]
    assert status == ["followed", "ignored?", "pending", None]


@pytest.fixture
def server(data):
    httpd = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _get(url, host=None):
    request = urllib.request.Request(url, headers={"Host": host} if host else {})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_http_routes(server, data):
    _write(data / "skill_router" / "runs.jsonl", {"timestamp": 1, "outcome": "use"})
    status, body = _get(server + "/")
    assert status == 200 and b"Hooks" in body
    with urllib.request.urlopen(server + "/hooks-web-ready.svg") as ready:
        assert ready.headers.get_content_type() == "image/svg+xml"
        assert ready.read().startswith(b"<svg ")
    assert _get(server + "/hooks-web-ready.svg", host="evil.example")[0] == 403
    assert json.loads(_get(server + "/api/logs")[1])[0]["file"] == "skill_router/runs.jsonl"
    assert json.loads(_get(server + "/api/tail?file=skill_router/runs.jsonl")[1])[0]["outcome"] == "use"
    assert _get(server + "/api/tail?file=../x.jsonl")[0] == 404
    assert _get(server + "/api/tail?file=skill_router/runs.jsonl&rows=abc")[0] == 400
    assert _get(server + "/nope")[0] == 404
    assert _get(server + "/api/logs", host="evil.example")[0] == 403


def _post(url, body, ctype="application/json"):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": ctype}, method="POST")
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_run_commands(server):
    commands = json.loads(_get(server + "/api/commands")[1])
    names = [c["name"] for c in commands]
    assert all(command["confirm_changes"] is True for command in commands)
    assert "skill_router" in names and not {"web", "watch", "label"} & set(names)
    assert _post(server + "/api/run", {"name": "web"})[0] == 404
    assert _post(server + "/api/run", {"name": "skill_router"}, "text/plain")[0] == 403
    assert _post(server + "/api/run", {"args": "x"})[0] == 400
    status, body = _post(server + "/api/run", {"name": "skill_router", "args": "status"})
    assert status == 200 and isinstance(body["output"], str) and "code" in body


@pytest.mark.parametrize(("name", "args", "target"), [
    ("settings", "add", "Claude Code"),
    ("settings", 'remove --host "codex"', "Codex"),
    ("te_patch", "rebuild codex", "Codex"),
    ("te_patch", "update", "Claude Code and Codex"),
    ("doctor", "--fix --yes", "Claude Code and Codex"),
])
def test_web_changes_require_confirmation(server, monkeypatch, name, args, target):
    calls = []
    monkeypatch.setattr(web, "run_command", lambda *command: calls.append(command) or {"code": 0, "output": ""})
    payload = {"name": name, "args": args}
    assert _post(server + "/api/run", payload) == (409, {"confirmation": {"target": target}})
    assert _post(server + "/api/run", {**payload, "confirmed": "true"})[0] == 409
    assert calls == []
    assert _post(server + "/api/run", {**payload, "confirmed": True})[0] == 200
    assert calls == [(name, args)]


def test_recent_commands_exposes_only_metadata(server, data):
    path = data / "core" / "web_commands.jsonl"
    assert json.loads(_get(server + "/api/recent-commands")[1]) == []
    _write(path,
           {"call_id": "first", "event": "start", "command": "doctor", "timestamp": 100, "args": "private"},
           {"call_id": "second", "event": "start", "command": "report", "timestamp": 200},
           {"call_id": "first", "event": "end", "returncode": 2, "duration_ms": 40, "output": "private"})
    assert json.loads(_get(server + "/api/recent-commands")[1]) == [
        {"command": "report", "started": 200, "status": "No result recorded", "code": None, "duration_ms": None},
        {"command": "doctor", "started": 100, "status": "Failed", "code": 2, "duration_ms": 40},
    ]


def test_shutdown_stops_only_the_local_web_server():
    with web.HooksServer(("127.0.0.1", 0), web.Handler) as httpd:
        serving = threading.Thread(target=httpd.serve_forever, daemon=True)
        serving.start()
        url = f"http://127.0.0.1:{httpd.server_address[1]}/api/shutdown"
        try:
            assert _get(url)[0] == 404
            assert _post(url, {}, "text/plain")[0] == 403
            foreign = urllib.request.Request(url, data=b"{}", headers={
                "Content-Type": "application/json", "Origin": "http://foreign.invalid",
            })
            with pytest.raises(urllib.error.HTTPError) as denied:
                urllib.request.urlopen(foreign)
            assert denied.value.code == 403
            assert _post(url, {}) == (200, {"ok": True})
            serving.join(timeout=2)
            assert not serving.is_alive()
        finally:
            httpd.shutdown()


def test_run_command_strips_quotes_and_uses_no_shell(data, monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(argv=argv, **kwargs)
        return type("Done", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    monkeypatch.setattr(web.subprocess, "run", fake_run)
    assert web.run_command("skill_pick", '"two words" plain D:\a\b')["output"] == "ok"
    assert seen["argv"][-3:] == ["two words", "plain", "D:\a\b"]
    assert not seen.get("shell") and seen["timeout"] == web.RUN_TIMEOUT
    assert web.run_command("skill_pick", '"unclosed')["code"] == 2


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.skipif(not hasattr(web.subprocess, "CREATE_NO_WINDOW"), reason="Windows console check")
def test_web_command_has_no_console_and_records_outcome_without_arguments(data, monkeypatch, host):
    def probe(argv):
        assert argv == ["settings", "add", "--host", host, "private-argument"]
        return ["-c", "import ctypes; print('no console' if not ctypes.windll.kernel32.GetConsoleWindow() else 'console')"]

    monkeypatch.setattr(web, "resolve_command", probe)
    result = web.run_command("settings", f"add --host {host} private-argument")
    assert result == {"code": 0, "output": "no console\n"}
    audit = (data / "core" / "web_commands.jsonl").read_text(encoding="utf-8")
    assert "private-argument" not in audit and "no console" not in audit
    start, end = map(json.loads, audit.splitlines())
    assert start["command"] == "settings" and start["event"] == "start"
    assert end["event"] == "end" and end["returncode"] == 0 and end["call_id"] == start["call_id"]


def test_run_command_requires_audit_before_starting(data, monkeypatch):
    (data / "core" / "web_commands.jsonl").mkdir()
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: pytest.fail("command ran without an audit"))
    assert web.run_command("skill_router", "status")["code"] == 1


def test_stats_route_and_page_use_the_moss_shell(server, data):
    base = server
    with urllib.request.urlopen(base + "/api/stats?days=1") as r:
        got = json.loads(r.read())
    assert set(got) == {"days", "hooks", "totals", "follow"}
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/api/stats?days=x")
    assert e.value.code == 400
    with urllib.request.urlopen(base + "/") as r:
        page = r.read().decode()
    assert 'class="app"' in page and "data-theme" in page and "http://" not in page and "https://" not in page  # offline: no remote scripts, fonts or images
    assert '<table class="hook-table"' in page and 'data-filter="failed"' in page
    assert 'getJson("/api/stats?days=1")' in page and 'getJson("/api/commands")' in page
    assert 'runWebCommand(c.name, args)' in page
