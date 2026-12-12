"""Self-check for hide_plugin_windows.py. Run: py -m pytest hooks/hide_plugin_windows"""
import json
import os
import subprocess
import sys

import hide_plugin_windows as h


def test_wrap_file_wraps_once_and_keeps_command_runnable(tmp_path):
    f = tmp_path / "hooks.json"
    cmd = 'HOOK_ROOT=$(echo "$X"); node "it\'s/a.js"'
    f.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": cmd}]}]}}))
    assert h.wrap_file(f, "demo", "pw.exe", "bash.exe") == 1
    assert h.wrap_file(f, "demo", "pw.exe", "bash.exe") == 0  # idempotent
    handler = json.loads(f.read_text())["hooks"]["SessionStart"][0]["hooks"][0]
    assert handler["statusMessage"] == "demo plugin hook"
    assert handler["command"] == "pw.exe" and handler["args"][-1].strip() == cmd


def test_wrap_file_migrates_old_string_form(tmp_path):
    import shlex
    f = tmp_path / "hooks.json"
    old = " ".join(['"pw.exe"', f'"{h.RUN_HIDDEN}"', '"bash.exe"', "-c", shlex.quote(' "$X/run" hook')])
    f.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}}))
    assert h.wrap_file(f, "demo", "pw.exe", "bash.exe") == 1
    handler = json.loads(f.read_text())["hooks"]["Stop"][0]["hooks"][0]
    assert handler["command"] == "pw.exe" and handler["args"][-1].strip() == '"$X/run" hook'


def test_wrap_file_ignores_other_shapes(tmp_path):
    f = tmp_path / "cursor.json"
    f.write_text(json.dumps({"hooks": {"sessionStart": [{"command": "x"}]}}))
    assert h.wrap_file(f, "demo", "pw.exe", "bash.exe") == 0


def test_hidden_launcher_runs_wrapped_command(tmp_path):
    bash = str(h.GIT_BASH) if h.GIT_BASH.exists() else "bash"  # a bare `bash` can be the WSL launcher on Windows
    args = h.wrap('"$X/run" || echo hi', bash)  # starts with a quote, like te-hook
    out = subprocess.run([sys.executable, *args], capture_output=True, text=True, env={**os.environ, "X": "/nope"})
    assert out.stdout.strip() == "hi"
