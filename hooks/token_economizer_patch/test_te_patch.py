"""Run: py -m pytest test_te_patch.py (needs git)."""
import json

import pytest
import subprocess

import te_patch


def _git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def test_apply_remove_and_conflict(tmp_path, monkeypatch):
    # fake "installed" copy: lib/tokeneconomizer/f.txt, patch adds a line to it
    inst = tmp_path / "inst"
    (inst / "lib" / "tokeneconomizer").mkdir(parents=True)
    f = inst / "lib" / "tokeneconomizer" / "f.txt"
    f.write_text("one\n", newline="\n")
    src = tmp_path / "src"
    (src / "tokeneconomizer").mkdir(parents=True)
    (src / "tokeneconomizer" / "f.txt").write_text("one\n", newline="\n")
    _git(src, "init", "-q")
    _git(src, "-c", "user.email=a@b", "-c", "user.name=t", "add", ".")
    _git(src, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "x")
    (src / "tokeneconomizer" / "f.txt").write_text("one\ntwo\n", newline="\n")
    patch = tmp_path / "p.patch"
    patch.write_bytes(subprocess.run(["git", "diff", "HEAD", "--", "tokeneconomizer"], cwd=src,
                                     capture_output=True, check=True).stdout)
    monkeypatch.setattr(te_patch, "patches", lambda: [patch])

    assert te_patch.state(inst, 'lib')[0] == "missing"
    assert te_patch.apply(inst, 'lib') == "applied now"
    assert f.read_text().splitlines() == ["one", "two"]
    assert te_patch.apply(inst, 'lib') == "applied"          # idempotent
    assert te_patch.remove(inst, 'lib') == "removed"
    assert f.read_text().splitlines() == ["one"]
    f.write_text("changed upstream\n", newline="\n")
    assert te_patch.state(inst, 'lib')[0] == "conflict"
    # upstream later ships its own history import: no patch needed, no conflict note
    history = inst / "lib" / "tokeneconomizer" / "plugin" / "history.py"
    history.parent.mkdir(parents=True)
    history.write_text("history_import = False")
    assert te_patch.state(inst, 'lib') == ("native", None)
    assert te_patch.apply(inst, 'lib') == "native"


def test_claude_off_flips_setting(tmp_path, monkeypatch):
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"enabledPlugins": {te_patch.KEY: True}, "model": "x"}))
    h = te_patch.ClaudeHost()
    monkeypatch.setattr(h, "settings", s)
    h.set_enabled(False)
    assert h.enabled() is False
    assert json.loads(s.read_text())["model"] == "x"


def test_codex_flag_roundtrip(tmp_path, monkeypatch):
    c = tmp_path / "config.toml"
    c.write_text("[other]\nenabled = true\n")
    h = te_patch.CodexHost()
    monkeypatch.setattr(h, "config", c)
    assert h.enabled() is True                      # absent = on
    h.set_enabled(False)
    assert h.enabled() is False
    h.set_enabled(True)
    assert h.enabled() is True
    assert c.read_text().count("[plugins.") == 1 and "[other]\nenabled = true" in c.read_text()


class Fake(te_patch.Host):
    name = "fake"

    def __init__(self, on, tmp):
        self.on, self.dir, self.n = on, tmp, 0

    def targets(self):
        return [(self.dir, "lib")] if self.n else []

    def enabled(self): return self.on

    def install(self):
        self.n += 1
        return True


def test_ensure_installs_only_enabled_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(te_patch, "apply", lambda t, p: "applied now")
    on, off = Fake(True, tmp_path), Fake(False, tmp_path)
    notes = te_patch.ensure([on, off])
    assert on.n == 1 and off.n == 0
    assert any("installed for fake" in n for n in notes) and any("applied" in n for n in notes)


def test_run_says_why_it_failed_and_finds_cmd_shims(tmp_path, monkeypatch):
    assert not te_patch.run("definitely-not-a-program-xyz", "a")
    assert "not found on PATH" in te_patch.outcome(False)
    assert te_patch.run(__import__("sys").executable, "-c", "pass") and te_patch.outcome(True) == "ok"
    assert not te_patch.run(__import__("sys").executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(3)")
    assert "exited 3" in te_patch.LAST_ERROR[0] and "boom" in te_patch.LAST_ERROR[0]
    if te_patch.os.name == "nt":  # `claude` is often claude.cmd: found through PATHEXT
        (tmp_path / "shim.cmd").write_text("@exit /b 0\r\n")
        monkeypatch.setenv("PATH", str(tmp_path) + te_patch.os.pathsep + te_patch.os.environ["PATH"])
        assert te_patch.run("shim", "x")


def test_install_cli_asks_first_and_checks_the_result(monkeypatch, capsys):
    ran = []
    flags = []
    monkeypatch.setattr(te_patch, "find", lambda p: None)

    def fake_run(cmd, *, creationflags):
        ran.append(cmd)
        flags.append(creationflags)
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(te_patch.subprocess, "run", fake_run)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert te_patch.install_cli() == 1 and not ran  # said no to both: nothing runs
    assert capsys.readouterr().out.count("official installer") == 2
    assert te_patch.install_cli(["codex"], yes=True) == 1 and len(ran) == 1 and "chatgpt.com/codex/install" in ran[0][-1]  # ran, still not found
    ran.clear()
    assert te_patch.install_cli(["claude"], yes=True) == 1 and "claude.ai/install" in ran[0][-1]
    assert flags == [te_patch.NO_WINDOW, te_patch.NO_WINDOW]
    monkeypatch.setattr(te_patch, "find", lambda p: "C:/x/" + p + ".exe")
    ran.clear()
    assert te_patch.install_cli() == 0 and not ran  # both installed: nothing runs


def _drive(monkeypatch, host, known, fail_first_add=False):
    calls, adds = [], []

    def fake(*cmd, **k):
        calls.append(cmd[2:4])
        if cmd[-1] == te_patch.KEY and cmd[2] in ("install", "add"):
            adds.append(1)
            return not (fail_first_add and len(adds) == 1)
        return True

    monkeypatch.setattr(te_patch, "run", fake)
    monkeypatch.setattr(te_patch, "find", lambda p: p)  # install() stops early when the CLI is not on PATH, as on CI
    monkeypatch.setattr(type(host), "has_marketplace", lambda self: known)
    return calls


@pytest.mark.parametrize("host", [te_patch.ClaudeHost(), te_patch.CodexHost()])
def test_install_adds_a_missing_marketplace_and_refreshes_a_known_one(monkeypatch, host):
    calls = _drive(monkeypatch, host, known=False)
    assert host.install() and ("marketplace", "add") in calls
    assert not any(c == ("marketplace", "update") or c == ("marketplace", "upgrade") for c in calls)  # nothing to refresh
    calls = _drive(monkeypatch, host, known=True)
    assert host.install() and ("marketplace", "add") not in calls  # known: refreshed, not added


@pytest.mark.parametrize("host", [te_patch.ClaudeHost(), te_patch.CodexHost()])
def test_install_re_adds_a_broken_marketplace(monkeypatch, host):
    calls = _drive(monkeypatch, host, known=True, fail_first_add=True)
    assert host.install() and ("marketplace", "remove") in calls and ("marketplace", "add") in calls


@pytest.mark.parametrize("host", [te_patch.ClaudeHost(), te_patch.CodexHost()])
def test_update_of_a_missing_marketplace_installs_instead(monkeypatch, host):
    calls = _drive(monkeypatch, host, known=False)
    assert host.update() and ("marketplace", "add") in calls


def test_claude_uninstall_of_nothing_is_ok(monkeypatch):
    def fake(*cmd, **k):
        te_patch.LAST_ERROR[0] = "exited 1: Plugin x not found in installed plugins"
        return False

    monkeypatch.setattr(te_patch, "run", fake)
    assert te_patch.ClaudeHost().uninstall() and te_patch.outcome(True) == "ok"


def test_claude_adds_the_marketplace_the_way_settings_declares_it(tmp_path, monkeypatch):
    host = te_patch.ClaudeHost()
    monkeypatch.setattr(host, "settings", tmp_path / "s.json")
    assert host.declared_source() == te_patch.SOURCE  # no settings: the default
    url = "https://github.com/microsoft/TokenEconomizer.git"
    (tmp_path / "s.json").write_text(json.dumps({"extraKnownMarketplaces": {"tokeneconomizer": {"source": {"source": "git", "url": url}}}}))
    assert host.declared_source() == url
    (tmp_path / "s.json").write_text(json.dumps({"extraKnownMarketplaces": {"tokeneconomizer": {"source": {"source": "github", "repo": "a/b"}}}}))
    assert host.declared_source() == "a/b"


def test_codex_adds_the_marketplace_the_way_config_declares_it(tmp_path, monkeypatch):
    host = te_patch.CodexHost()
    monkeypatch.setattr(host, "config", tmp_path / "config.toml")
    assert host.declared_source() == te_patch.SOURCE  # no config: the default
    url = "https://github.com/microsoft/TokenEconomizer.git"
    toml = ["[x]", "a = 1", "", "[marketplaces.tokeneconomizer]", 'source_type = "git"', f'source = "{url}"', "", "[y]", 'source = "no"']
    (tmp_path / "config.toml").write_text(chr(10).join(toml))
    assert host.declared_source() == url


def test_install_says_once_when_the_cli_is_missing(monkeypatch):
    monkeypatch.setattr(te_patch, "find", lambda p: None)
    calls = []
    monkeypatch.setattr(te_patch, "run", lambda *c, **k: calls.append(c) or True)
    for host in te_patch.HOSTS:
        assert not host.install() and not calls
        assert te_patch.outcome(False).count("not found on PATH") == 1 and f"install-cli {host.name}" in te_patch.LAST_ERROR[0]


def test_claude_commands_are_audited_and_skipped_when_they_cannot_be(monkeypatch):
    from core.py import claude_audit

    seen = []
    monkeypatch.setattr(te_patch, "find", lambda p: "C:/x/claude.exe")
    monkeypatch.setattr(claude_audit, "run", lambda argv, **k: seen.append((argv, k["source"], k["purpose"]))
                        or subprocess.CompletedProcess(argv, 0, b"", b""))
    assert te_patch.run("claude", "plugin", "install", te_patch.KEY)
    assert seen == [(["C:/x/claude.exe", "plugin", "install", te_patch.KEY], "te_patch", f"plugin install {te_patch.KEY}")]
    assert te_patch.run("codex", "plugin", "add", te_patch.KEY) and len(seen) == 2  # codex is recorded too

    def refuse(argv, **kwargs):
        raise claude_audit.AuditError("cannot write")

    monkeypatch.setattr(claude_audit, "run", refuse)
    monkeypatch.setattr(te_patch.subprocess, "run", lambda *a, **k: pytest.fail("ran without a record"))
    assert not te_patch.run("claude", "plugin", "update", te_patch.KEY) and "cannot write" in te_patch.LAST_ERROR[0]


def test_ensure_warns_when_claude_calls_cannot_be_audited(tmp_path, monkeypatch):
    monkeypatch.setattr(te_patch, "apply", lambda t, p: "applied")
    monkeypatch.setattr(te_patch, "hidden_apply", lambda t, p: "applied")
    monkeypatch.setattr(te_patch, "audit_apply", lambda t, p: "conflict")
    host = Fake(True, tmp_path)
    host.n, host.audited = 1, True
    assert any("NOT audited" in n for n in te_patch.ensure([host]))
    monkeypatch.setattr(te_patch, "audit_apply", lambda t, p: "applied")
    assert te_patch.ensure([host]) == []


def test_hidden_patch_is_found_and_matches_the_installed_file():
    """The real patch reverses cleanly on the installed plugin (applied) or applies to it (missing), never conflicts."""
    names = [p.name for p in te_patch.hidden_patches()]
    assert names == ["winspawn-hidden.patch"]
    for target, prefix in te_patch.ClaudeHost().targets():
        assert te_patch._family_state(te_patch.hidden_patches(), target, prefix)[0] in ("applied", "missing")


def test_audit_patch_applies_and_removes_beside_the_history_patch(tmp_path, monkeypatch):
    target = tmp_path / "inst"
    (target / "lib" / "tokeneconomizer").mkdir(parents=True)
    patch = tmp_path / "claude-audit.patch"
    patch.write_text("diff --git a/tokeneconomizer/new.py b/tokeneconomizer/new.py\nnew file mode 100644\n"
                     "--- /dev/null\n+++ b/tokeneconomizer/new.py\n@@ -0,0 +1 @@\n+x = 1\n", newline="\n")
    monkeypatch.setattr(te_patch, "audit_patches", lambda: [patch])
    monkeypatch.setattr(te_patch, "AUDIT_POINTER", tmp_path / "pointer")
    assert te_patch.audit_apply(target, "lib") == "applied now"
    assert te_patch.audit_apply(target, "lib") == "applied"
    assert (tmp_path / "pointer").read_text(encoding="utf-8") == str(te_patch.AUDIT_MODULE)
    assert te_patch.AUDIT_MODULE.is_file()
    assert te_patch.audit_remove(target, "lib") == "removed" and not (target / "lib" / "tokeneconomizer" / "new.py").exists()
