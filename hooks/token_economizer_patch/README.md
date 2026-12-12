# TokenEconomizerPatch

Installs TokenEconomizer for Claude Code and Codex when missing, then keeps the Claude-history bootstrap patch on it across updates.

- `history-bootstrap.patch`: our changes to upstream `tokeneconomizer/`.
- `te_patch.py`: SessionStart hook on both hosts (`~/.claude/settings.json`, `~/.codex/hooks.json`).
  - plugin missing on an enabled host: runs `<host> plugin marketplace add microsoft/TokenEconomizer` and the host's plugin install, detached in the background (lock `.ensure.lock`);
  - plugin installed: re-applies the patch if an update dropped it;
  - upstream changed the same lines: status `conflict`, bootstrap stays off there until `refresh`.
  - Fails open; speaks only on install, re-apply or conflict.
- `claude-audit*.patch` (one per upstream version: `claude-audit.patch` for the copy Claude runs,
  `claude-audit-747b801.patch` for the checkout Codex runs) makes the plugin record its `claude` and `codex` calls
  through `core/py/claude_audit.py`; it is applied, removed and checked together with the history patch, and
  `te_patch.py` writes the recorder's path to `~/.tokeneconomizer/claude_audit_path`. `refresh` rebuilds only
  the history patch. `te_patch.py`'s own `claude plugin` commands are recorded too.
- `winspawn-hidden.patch` (Windows only): when a chat is deleted or the app closes, the plugin's `SessionEnd` fold falls back to
  starting its helper through WMI with `python.exe`, which opens a console window. The patch uses `pythonw.exe` there.
  Applied, removed and checked with the other patches.
- Per-host switch: Claude `enabledPlugins`, Codex `[plugins."tokeneconomizer@tokeneconomizer"] enabled`. A host switched off is not installed or patched.

```
py te_patch.py status
py te_patch.py off [claude|codex]   # disable plugin, remove patch
py te_patch.py on  [claude|codex]   # enable plugin, install if missing, apply patch
py te_patch.py ensure               # install + patch now, in the foreground
py te_patch.py update [claude|codex]   # remove patch, update from the marketplace, re-apply
py te_patch.py rebuild [claude|codex]  # uninstall, reinstall from the marketplace, apply patch
```

The CLI's `te_patch` command (also on the web Home page) runs these: pick Claude or Codex, then Status, Update, Rebuild, Turn ON, Turn OFF, Run tests, Back.

```
py te_patch.py refresh              # rebuild patch from the Claude marketplace clone's git diff
```

Not verified: the Codex install and patch on a real machine. Codex drops the `lib` symlink on install, so the package is imported from the marketplace checkout; `CodexHost.targets` looks for that under `~/.codex`. If it is not found, `status` shows Codex as not installed and nothing is patched.
Also, Codex's history import is not implemented: the patch reads only `~/.claude/projects`.
`test_live_history.py` is a copy of the feature test (belongs in the clone's `tests/`). Tests: `py -m pytest test_te_patch.py`.
