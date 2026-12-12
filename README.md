# Hooks

My Claude Code and Codex hooks in one repo. Eight hooks live under `hooks/` (see "Project layout"); the big one is the opt-in skill router, **OFF by default**:

- **Skill router** — classifies each message against your installed skill catalog and suggests the best-fitting skill, so I invoke it directly instead of guessing.

It classifies with **Jev** (remote, paid, via TypeSafe's own API). The router never blocks a message — any failure, timeout, or low confidence just falls back to normal behavior, as if the router wasn't there.

## Shared script pool

Claude Code and Codex share this repo’s untracked `.scripts/` folder from any project.
Save flat UTF-8 `.py`, `.ps1`, `.sh`, or `.js` files with `purpose:`, `usage:`, `tags:`, and
`keywords:` in comments or a docstring within the first 15 lines. Use comma-separated
tags and keywords. Tags can be `any`, a project folder name, or `git`, `python`, `pnpm`,
`node`, or `docker` to require a matching project marker.

From any project, run `python "<Hooks path>/hooks/script_pool/find.py" duplicate files`.
Add `--cwd DIR` to search for another project or `--limit N` to change the default of
three. Search uses the local `.scripts/index.db` SQLite FTS index. CLI misses go to
`.data/script_pool/runs.jsonl` for edits to `hooks/script_pool/synonyms.json`. Run scripts
read-only by default and require `--apply` for writes or deletes.

## How it works

Claude Code's `UserPromptSubmit` hook can't replace a response or pick a model outright — it can only inject extra context or block a prompt. So the actual flow is:

1. A hook (`hooks/skill_router/hook.py`) runs before I see your message. It classifies the message and injects a tag like `[SKILL_SUGGESTION skill=code-review confidence=78%]`.
2. I read that tag and act on it per the rules in `CLAUDE.md`: invoke the suggested skill; with no tag, pick normally myself.
3. The hook fails open: any exception, timeout, or missing dependency and the tag is simply never emitted — you get normal behavior, nothing blocks.

## Setup

```bash
python -m venv .venv
```

Copy `.env.example` to `.env` and add your TypeSafe API key:

```
TYPESAFE_API_KEY=your-key-here
```

## Turning routers on/off

Defaults to **OFF**. Toggle with the CLI:

```bat
.venv\Scripts\python.exe -m core.py.tools.cli skill_router on|off|status
```

Or hand-edit `.data/skill_router/state.json` directly — `{"enabled": true|false}`.

**Privacy note**: every message you send while a router is ON is sent to TypeSafe AI (Jev's maker) over its API. Keep the routers off for private work. Prompts that mention secrets (`.env`, passwords, API/SSH/private keys, access tokens, credentials, `sk-…` keys; see `core/py/privacy.py`) are skipped automatically, but that match is a safety net, not a guarantee.

## Configuration

Each router has its own `config.json` (shown merged here; the batch size only matters to the skill router):

```json
{
  "confidence_threshold": { "jev": 60 },
  "skill_picker_batch_size": 20,
  "skill_min_confidence": { "loop": 85 }
}
```

| Setting | What it does |
|---|---|
| `confidence_threshold` | Cutoff a classification must clear before it's trusted enough to act on (`decision=use`). Below it, the router's pick is ignored and things proceed normally. This is a safety gate, not an accuracy knob — raising it reduces wrong dispatches at the cost of also losing some correct ones. |
| `skill_picker_batch_size` | Skill catalogs larger than this get split into batches, each judged separately, with a final round among batch winners. Batching has a real trade-off (see `hooks/skill_router/picker.py` for the tested reasoning) — don't lower it casually. |
| `skill_min_confidence` | Per-skill floor above the global threshold, for skills that over-trigger (suggested often, rarely followed). A skill named here needs at least that confidence. `report --skills` lists the least followed ones. |
| `skip_prompt_chars` | Prompts this long or longer are not classified (default 400; 0 = classify everything). Long pasted logs and summaries made 22% of the calls and 8% of those suggestions were followed. The run log records `reason: long`. |

These live in `hooks/skill_router/config.json`. Anything set in `.env` (`CONFIDENCE_THRESHOLD`, `SKILL_PICKER_BATCH_SIZE`) overrides them, for quick one-off testing; see "Config and env" below.

## Skill router details

- Confidence-tag format: `[SKILL_SUGGESTION skill=<name> confidence=<N>%]`
- The catalog is built on every hook run (`hooks/skill_router/catalog.py`) from the `SKILL.md` files of installed plugins and the `.claude/skills` of the current folder and its parents: name plus the first sentence of the description. Skills with `disable-model-invocation: true` are left out. `~/.claude/skills` is not scanned (here it only mirrors the remote `anthropic-skills:*`).
- Skills with no usable file (Claude Code built-ins, remote `anthropic-skills:*`, a few plugin skills) are listed by hand in `hooks/skill_router/builtins.py`. A month after `VERIFIED`, the skill hook adds a `[BUILTIN_SKILLS_CHECK ...]` tag (at most once a day) asking Claude to compare that list with its own skill list, fix it and bump `VERIFIED`.
- Jev only ever *names* a skill (or `"none"`) — never runs or writes anything.
- Manual, on-demand test (no toggle needed): `.venv\Scripts\python.exe -m core.py.tools.cli skill_pick "your request text"`
- Always-on hook mode has its own switch (`.data/skill_router/state.json`).

## Training data / fine-tuning path

Every classification can be reviewed and turned into labeled data, for example to evaluate Jev's picks or to fine-tune a classifier of your own. This repo includes the data-collection half of that pipeline:

1. **Logging** — while a router is ON, every real classification is appended locally to `.data/skill_router/decisions.jsonl`. Nothing is sent anywhere beyond the classifier call that already happens.
2. **Review/correct** — `.venv\Scripts\python.exe -m core.py.tools.cli label skill` walks unreviewed entries one at a time: press Enter to accept the prediction, or type the correct label. Confirmed entries move to `.memory/core/labeled.jsonl`. Reruns only show new entries.
3. **Export** — `.venv\Scripts\python.exe -m core.py.tools.cli export skill > out.jsonl` converts labeled data into the `{state, questions, gold}` shape the fine-tuning notebook expects.

`.data/` and `.memory/` are gitignored — they are your data. The notebook's own benchmark used ~1,200 labeled cases; that's a rough sizing reference, not a hard requirement.

The decision log includes `session_id`. The PostToolUse hook records only the session, tool, target skill, and timestamp in `.data/core/followed.jsonl`, without tool prompts. The watcher (`.venv\Scripts\python.exe -m core.py.tools.cli watch`) shows these actions as green `followed` when they match the latest applicable `use` decision in the same session within five minutes, or yellow `unprompted` otherwise. To install every hook of this folder (noise_filter, coding_rules, te_patch, session_temp_cleanup, source_of_truth, hide_plugin_windows, skill_router, followed-tracking) run `run.bat setup` (it asks first) or `.venv\Scripts\python.exe -m core.py.tools.manage_hooks add [--host codex]` yourself; installation updates your Claude or Codex hook file. A hook already installed with another node or python path counts as installed, and other hooks in the file are left alone.

With the followed hook installed and `followed.jsonl` present, a live `use` decision with no matching action after 90 seconds prints a red `ignored?` hint once. The question mark matters: Claude may legitimately answer directly for a short reply that needs conversation context, and a skill suggestion is a hint, not a command.

## Router optimizer

Tunes the skill router from your own logged prompts: per-skill confidence floors and the one-line descriptions the
router sends to Jev. A change is kept only when the score on a separate selection set rises.

```bat
.venv\Scripts\python.exe -m core.py.tools.cli router_opt sample
.venv\Scripts\python.exe -m core.py.tools.cli router_opt label claude
.venv\Scripts\python.exe -m core.py.tools.cli router_opt label codex
.venv\Scripts\python.exe -m core.py.tools.cli router_opt review
.venv\Scripts\python.exe -m core.py.tools.cli router_opt label user
.venv\Scripts\python.exe -m core.py.tools.cli router_opt tune
.venv\Scripts\python.exe -m core.py.tools.cli router_opt optimize --dry-run
.venv\Scripts\python.exe -m core.py.tools.cli router_opt optimize
.venv\Scripts\python.exe -m core.py.tools.cli router_opt test
.venv\Scripts\python.exe -m core.py.tools.cli router_opt apply
```

- **Claude and Codex:** the commands above tune Claude. Add `--host codex` to each one to tune the router for Codex
  (its logged prompts and skill catalog, with separate sample, labels and proposal). `optimize --agent claude|codex`
  picks who proposes edits (default: the host).
- **Two labelers:** run both `label claude` and `label codex` on each host. Each labels blind. A row's label is the
  skills both accept; rows where they share none are conflicts and stay out of the scores until you answer them.
  `review` asks about conflicts and about rows where Jev differs from the shared label, then spot-checks 10% of the
  rest. A row only one agent labeled uses that label.
- **Privacy:** each host's sampled prompts go to both Claude and OpenAI (labels), to the chosen agent (edits) and
  again to Jev (replay).
- **Cost:** `optimize` and `test` make paid Jev calls (cap 8000 per run); labels and edits use your Claude or
  ChatGPT plan.
- **Agent calls** run without asking, at most 40 per command (`--max-agent-calls`); each one is recorded (see
  [Claude and Codex call audit](#claude-and-codex-call-audit)). Codex runs read-only, without tools, hooks, user
  config or saved session, and an answer is refused if it used a tool.
- `apply` writes `description_overrides` or `codex_description_overrides`; the confidence floors are shared by both.
- **Labeling:** when more than one skill fits, type them comma separated (`1,2` or names), or tick several on the web
  page. Add a skill only if suggesting it alone would be right.
- **In the browser:** the **Review** page (`run.bat`, then `R`) does the work of `review` and `label user` with the
  same queue and label files, so you can switch between them.
- **Score:** correct suggestion (any accepted skill) +1, wrong suggestion -2, none 0.
- `test` is meant to run once. `tune` starts a new proposal from the live descriptions, so run it before `optimize`.
- Only `apply` changes `hooks/skill_router/config.json`; it asks first and keeps a backup. To undo, copy the backup
  from `.data/skill_router/opt/` back.

## Claude and Codex call audit

Every `claude` and `codex` CLI call made by these hooks and by TokenEconomizer is recorded in
`.data/core/claude_calls.jsonl` (the name predates Codex). Calls run without asking.

| Source | Calls |
|---|---|
| `router_opt` | `claude -p` and `codex exec` for labeling and description edits |
| `te_patch` | `claude plugin ...` and `codex plugin ...` (marketplace and plugin commands) |
| `tokeneconomizer` | loop-guard judge and redirect, micro-skills proposer, `claude --help`, `toolprune refresh-catalog` and `measure`; `codex exec`, `features list` and `debug prompt-input` (through the `claude-audit*.patch` files) |

```bat
.venv\Scripts\python.exe -m core.py.tools.cli claude_audit [--source tokeneconomizer] [--program codex] [--last 0]
.venv\Scripts\python.exe -m core.py.tools.cli claude_audit --show 12
```

- Each call has a record written before it runs and one after: source, purpose, full command, folder, calling
  process and parent session, full input and output, errors, exit code, duration, model, tokens, list-price estimate,
  permission denials, endpoint host and whether an API key was set (never its value).
- If the record cannot be written, the call does not run (the loop guard or a plugin install then does nothing).
- The log holds prompts, code and command output in **plain text**, is never rotated and is part of the backup export.
  The web Logs page shows it, with input and output hidden until you tick "show prompts".
- For `codex`, the prompt passed as an argument is stored as input; usage comes from its JSON events, the model only
  from `-m`, and there is no price estimate.
- Not recorded: other plugins' hooks, `claude` or `codex` that you start yourself, other agent CLIs the plugin can
  use (Copilot, Pi and so on), and calls from before this log.
- A TokenEconomizer update can stop the patch from fitting. A session then starts with a "NOT audited" warning and
  `run.bat doctor` reports it; those plugin calls go unrecorded until the patch is updated.

## Codex

The hooks also run under Codex. Claude Code stays the default; Codex gets its own install target:

```bat
.venv\Scripts\python.exe -m core.py.tools.manage_hooks add --host codex
```

This adds the hooks below to `~/.codex/hooks.json` (`--host codex remove` takes them out again; other hooks in the file are kept). **Codex runs a hook only after you trust it**: open Codex and review the new hooks with `/hooks`. Installing changes your Codex config, so you run it yourself, as with Claude.

| Hook | On Codex |
|---|---|
| `coding_rules` | yes: SessionStart |
| `source_of_truth` | yes: SessionStart, and after `apply_patch` / Bash |
| `token_economizer_patch` | yes: SessionStart (it already patched both hosts) |
| `skill_router` | yes: `--host codex`. Its catalog is `.agents/skills` (project and `~/.agents`) plus the skills of Codex plugins. The tag tells Codex to use `$skill`, so no global protocol file is needed |
| `noise_filter` | no: Codex accepts a command rewrite only together with an auto-approval and runs `pwsh.exe` on Windows. Replacing the result afterwards (tried 2026-11-28 in a real session) does not reach commands run by Codex's code mode: the script still got the full output |
| followed-tracking | yes, differently: Codex has no Skill tool, so a shell command that names a `skills/.../SKILL.md` counts as loading that skill (a skill loaded another way is missed). Codex suggestions count as `followed` / `ignored?` only from the first such record on |
| `script_pool` | yes: SessionStart, UserPromptSubmit, and after `apply_patch` / Bash. Codex has no failure event, so a failed run is read from the output header (not checked in a live session) |
| `hide_plugin_windows` | no: Codex trusts a hook by its content, so rewrapping plugin hooks would switch them off until you review them again after each plugin update |

The command strings were checked to run in bash, cmd and PowerShell, and the stdin and stdout fields follow Codex's hook documentation (`prompt`, `tool_name`, `hookSpecificOutput.additionalContext`). The run logs show `coding_rules`, `source_of_truth`, `token_economizer_patch`, `session_temp_cleanup` and `skill_router` running under Codex. Followed-tracking was checked in a real Codex session on 2026-11-28.

If `~/.codex/hooks.json` already has hooks from before the restructure (an entry for `TokenEconomizerPatch/te_patch.py`, or a copy of `noise-filter-pretooluse.js` under `~/.codex/hooks/`), they are not touched. The first points at a path that no longer exists, so remove it in `/hooks`.

## Web interface

```bat
run.bat                  # menu: 1 web page, R web page opened on Review, 2 patch, 3 setup, 4 health, U update
run.bat web              # starts the web page and opens it in your browser (`--page review` opens Review)
run.bat setup            # new device: health check, then offers to create .venv, install the hooks in Claude and Codex, install cryptography
run.bat doctor           # health check: Python, .venv, node, cryptography, Claude and Codex CLIs, TokenEconomizer, hook files exist, hooks installed (`--fix` offers to install what is missing)
run.bat update           # git pull --ff-only (from the menu it then restarts)
.venv\Scripts\python.exe -m core.py.tools.report [--days N] [--split DATE] [--hook NAME] [--skills]   # per-hook runs, speed, outcomes, follow rate, before/after a date
```

On Windows, double-click `web.vbs` after the first setup to open a loading page straight away. It switches to Hooks Web when the server is ready. Choose **Shut down** in the sidebar to stop the web server. Claude Code and Codex hooks stay active. `run.bat web` is the foreground launcher and opens `http://127.0.0.1:8765/` (`--port N` changes it). The page follows the grey console style (skill `grey-console-frontend`): a collapsible sidebar (Ctrl+B), a Light / Dark / System theme, and these pages:

- **Overview**: 24-hour numbers (runs, skill follow rate, median time, failures), a hook activity table with OK, skipped, and failed counts and a failure filter, plus the command console (Ctrl+K filters it). The console offers the commands the CLI offers (`skill_router`, `skill_pick`, `te_patch`, `source_of_truth`, `calibrate`, `export`, `settings`), each with an arguments box and a Run button; the output shows under the card. A command stops after 120 seconds and gets no keyboard input. `web` (this server), `watch` (live terminal view) and `label` (interactive review) run from the terminal with the CLI.
- **Review** (`core/py/tools/router_opt/web_review.py`): labels the router optimizer's rows, for Claude or Codex. The Review set asks about the agents' disagreements first, then spot checks, then rows where Jev differs (optional: unanswered ones keep the agents' label). The Test set shows the prompt only. Options show each skill's description and never say who picked them; search adds any other skill; keys `1`-`9`, `N`, `Enter`, `S` and `P` work. It shows logged prompts as soon as you open it.
- **Backup**: export `.data/`, `.memory/` and `.scripts/` (the script pool, without its search index) as one `hooks-backup-<time>.zip` in a folder (Browse button), or with a password as an encrypted `.hbk`. Import takes a backup file or a folder (newest backup in it; an older plain `data/` + `memory/` copy also works), overwrites same-named files and keeps the rest. With the `cryptography` package installed (`run.bat setup` offers it) the `.hbk` is AES-256-GCM with a scrypt key; without it, a stdlib-only format is used (scrypt key, HMAC-SHA256 counter-mode cipher, HMAC tag checked before decrypting), which is home-built. Both open on any device that has `cryptography`; a GCM file cannot be opened without it. Details in `core/py/tools/transfer.py`.
- **Health**: the `doctor` check (with a Fix button for what is missing) and the `report` of runs, speed and follow rate, without opening a terminal.
- **Skills & plugins** (`core/py/tools/skills_sync.py`): lists the global skills (real folders in the workspace `.agents/skills`, linked from `~/.claude/skills` and `~/.codex/skills`) and the plugins of both tools. Actions, each with a plan you confirm first:
  - **Sync**: adds the missing link where a skill exists in only one tool; a real folder in one tool is moved into the store and linked from both. A project skill linked only into Codex is left alone (use Make global). Plugins: Add to Claude / Add to Codex copies the entry and its git marketplace to the other tool's config (local marketplaces are refused).
  - **Add to / Remove from one tool**: per skill, a button links it into Claude or Codex from the other tool, or takes it out of that tool only (the link or folder goes to Trash; the other tool and the stored folder stay).
  - **Delete**: a skill goes from both tools (links and the real folder); a plugin goes from `installed_plugins.json`, `settings.json` and `config.toml` (optionally its downloaded files). Everything moves to `.data/trash/<time>/` with every edited config backed up, and the Trash list restores it.
  - **Project-only skills and plugins**: found by scanning the folders listed under "Folders to check" (default: the workspace; add or remove folders there; skips `node_modules`, `.venv`, dot folders, depth 4). Open folder shows one in Explorer. Refresh re-scans. Make global copies a skill to the store and links both tools (the project copy is kept, replaced by a link, or trashed); a plugin switched on in a project's `.claude/settings.json` moves to the user settings.
  - **Export / import**: one `hooks-skills-<time>.zip` (or `.hbk` with a password) holds all global skills, the ticked project skills and `plugins.json`. Import puts skills back (old copies to Trash; skills identical to the installed copy are skipped) and merges plugins; plugins from a local-only marketplace are skipped with a note.
  - A running Claude Code or Codex keeps a deleted plugin loaded until restart.
- **Logs**: one tab per log under `.data/` (`runs.jsonl`, `decisions.jsonl`, `failures.jsonl`, `followed.jsonl`), newest row first, refreshed every 2 seconds, with a text filter. Each tab shows how long ago its log was last written (hover for the time; a `runs` log idle for 3+ days is flagged: is the hook still installed?). Decision rows get the watcher's `followed` / `pending` / `ignored?` status. Prompt text is hidden until you tick "show prompts".

The server listens on 127.0.0.1 only and rejects other Host headers. Running a command needs a POST with `Content-Type: application/json`, which other websites cannot send without a CORS preflight this server never grants. Home can change things (`settings add`, `te_patch apply`, `skill_router on`), exactly like the CLI; Review appends your labels; the logs are read-only. On Windows, web commands for either host run without a terminal window. Logs → `core/web_commands.jsonl` records command names, start and end events, exit codes, and durations. It omits arguments and command output.

## Project layout

```
core/                   # shared code, one folder per language; both write the same .data/ logs
├── py/                 # for the Python hooks
│   ├── classifiers.py, provider.py   # the classifier (Jev) and its threshold
│   ├── config.py, env_load.py        # hooks/<hook>/config.json and layered .env
│   ├── paths.py, json_store.py       # folders under the root, JSON state/stats base
│   ├── training_log.py, runlog.py    # append-only JSONL logs (rotated at 10 MB); one runs.jsonl line per hook run
│   ├── hook_io.py, privacy.py        # payload in, tag out, skip rules
│   ├── toggle_cli.py, run_hook.py    # shared toggle CLI; runs a hook from any working folder
│   └── tools/                        # manage_hooks, watch_decisions, web (+ web.html, web-loading.html), calibrate, report, doctor, label_review, export_training_data, log_followed, skills_sync, transfer, router_opt/
└── js/                 # for the Node hooks: paths.js, log.js, runlog.js (same data folders and log format as py; tests/test_js_core.py checks the log agrees)
hooks/
├── skill_router/       # skill picker: catalog, built-ins, picker, hook, state, toggle, config.json
├── coding_rules/       # SessionStart: injects my global coding rules (node)
├── noise_filter/       # PreToolUse(Bash): trims long output of installs, builds, full test runs (node); review 2026-11-19, remove if it saves under 10%
├── source_of_truth/    # keeps AGENTS.md as the single source for CLAUDE.md and skills
├── hide_plugin_windows/   # SessionStart: wraps plugin hooks so they open no terminal window (Windows)
├── session_temp_cleanup/  # SessionStart: deletes temp folders of chats that no longer exist
├── script_pool/        # shared reusable scripts in .scripts/, found by SQLite FTS search (no model)
└── token_economizer_patch/   # reapplies my patch on TokenEconomizer after updates
tests/                  # offline tests (`python -m pytest tests`); tests/manual/ holds real-classifier scripts (run with python -m tests.manual.<name>). The last two hooks keep their tests beside them.
run.bat web             # web interface on 127.0.0.1, opens the browser: Overview, Logs, Skills & plugins, Backup, Health
.claude/                # settings.json
CLAUDE.md, AGENTS.md    # agent instructions (CLAUDE.md adds the skill router protocol)
.env.example            # copy to .env
```

### Local folders (all gitignored: every `.*` path is, except `.gitignore`, `.github/`, `.claude/`, `.env.example`)

| Folder | Holds |
|---|---|
| `.data/<hook>/` | what a hook creates: `state.json`, `stats.json`, `decisions.jsonl`, `runs.jsonl` (every run: event, folder, outcome, duration; no prompt text); `.data/core/` has the shared `followed.jsonl` and `failures.jsonl` |
| `.memory/` | what improves a hook: `core/labeled.jsonl`, the reviewed examples (`label_review`) |
| `.scripts/` | the shared script pool and its search index (`hooks/script_pool`); part of the backup export |
| `.venv/` | the Python environment the hooks run with |

### Config and env

- `hooks/<hook>/config.json` holds that hook's settings. `.env` at the root holds global values (the Jev key); `hooks/<hook>/.env` overrides them for one hook. A real environment variable beats both.

## Known limitations

- Skill-picker batching can eliminate a correct answer before the final round if a topically-similar skill in the same batch scores higher (verified case: `loop` lost to `schedule` before ever facing its actual competitor). Raising the batch size to avoid this made the classifier *noisier* with more simultaneous options instead — a real trade-off, not a simple fix.
- Two near-duplicate skills in a catalog (e.g. two "schedule" skills) will confuse the picker regardless of tuning; worth consolidating if you hit this.

## Keeping prompts private

Prompts that look like secrets are never sent to the classifier. To keep more out, add rules in either file (same keys):

- global: `.privacy.json` in this repo's root (git-ignored)
- per project: `.claude/hooks-privacy.json` in the project folder or any parent; the nearest one wins

```json
{ "folders": ["D:/Clients"], "patterns": ["acme", "salary"] }
```

| Key | Where | Meaning |
|---|---|---|
| `folders` | global | prompts from these folders and below are never sent |
| `patterns` | both | prompts matching any regex (case-insensitive) are never sent; project patterns add to global ones |
| `private` | project | `true`: nothing from this project is sent. `false`: ignore the global `folders` here |
| `inherit` | project | `false`: ignore the whole global file for this project |

A file that exists but cannot be parsed counts as private.
