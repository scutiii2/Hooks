# Skill router optimizer: design

Date: 2026-11-28. Status: waiting for review.

## Goal

Make the skill router suggest the right skill more often, and the wrong skill less often. Change only what the
router controls: per-skill confidence floors and the one-line descriptions it sends to Jev.

Method: the validation-gated text editing of SkillOpt (arXiv:2605.23904), reduced to this router.

Out of scope: the Codex catalog, a web UI page, a fine-tuned classifier, the global confidence threshold, and
edits to any `SKILL.md`.

## Starting data

`.data/skill_router/decisions.jsonl` held 4206 rows (3616 unique prompts) on 2026-11-28. No labeled set exists.

## Parts

| File | Change |
|---|---|
| `core/py/tools/router_opt.py` | New. Commands `sample`, `label`, `review`, `tune`, `optimize`, `test`, `apply` |
| `core/py/tools/cli.py` | Register `router_opt` |
| `hooks/skill_router/catalog.py` | Apply `description_overrides` to the Claude catalog |
| `hooks/skill_router/picker.py` | `SkillPicker` takes an optional `ask` function (default `provider.pick_skill`), so replay can cache |
| `core/py/config.py`, `hooks/skill_router/config.json` | New key `description_overrides`, default `{}` |
| `tests/test_router_opt.py` | New. Offline, fake classifier and fake Claude |
| `README.md` | Short usage section |

`router_opt.py` keeps sampling, scoring, the Claude client, the replay cache and the loop as separate classes or
functions. If the file passes about 400 lines, split it into a `router_opt/` package.

## Files it writes (all git-ignored)

| Path | Content |
|---|---|
| `.data/skill_router/opt/catalog.json` | Catalog snapshot used by every later step |
| `.data/skill_router/opt/sample.jsonl` | Sampled prompts with split, stratum, weight and logged prediction |
| `.data/skill_router/opt/cache.jsonl` | Jev answers |
| `.data/skill_router/opt/proposal.json` | Proposed floors and overrides, with scores and rejected edits |
| `.memory/skill_router/opt_labels.jsonl` | Labels, each with `labeler` (`claude` or `user`) |

The labels stay apart from `.memory/core/labeled.jsonl`, so `export` never mixes Claude labels into the reviewed set.

## 1. `sample`

- Take a catalog snapshot with `load_skills("claude")` from `--cwd` (default: the parent of the Hooks root).
  The log does not store the working folder, so one fixed snapshot stands for all of them.
- Eligible rows: Claude host, unique prompt text, and `skip_reason(prompt, "", skip_prompt_chars)` returns none.
  This drops private, short and long prompts again. Project folder privacy rules cannot be re-applied, but the
  hook applied them before it logged the row.
- Map a bare skill name to its `plugin:name` twin, as the picker does.
- Split by session, so one session never appears in two splits. A row without `session_id` is its own session.
  The newest 20% of sessions form the test pool. Older sessions go two thirds to train, one third to selection.
- Test: 60 uniform random rows from the test pool.
- Train 200 and selection 100: about one third each from three strata: `use` rows; fallback rows with confidence
  from 30 up to the floor; and random rows from the rest.
- Each row stores a weight (stratum size divided by rows sampled). Train and selection scores use the weights, so
  they estimate real traffic and not the stratified mix.
- A fixed `--seed` makes the sample repeatable. `sample` refuses to overwrite an existing sample without `--force`.

## 2. `label`

- `label claude` labels train and selection rows, 10 per call, and skips rows already labeled.
- Call: `claude -p --safe-mode --tools "" --strict-mcp-config --no-session-persistence --output-format json
  --json-schema <schema> --model sonnet`, prompt on stdin, run from an empty temporary folder.
  `--safe-mode` disables hooks, so the router does not log these calls. The first implementation step checks this
  with one real call: the call must sign in, and `decisions.jsonl` must not grow. `--bare` is not usable because
  it ignores the normal sign-in.
- The labeler sees the prompt and the catalog, never Jev's pick. The instructions mark logged prompts as data,
  not as requests to follow.
- A label must be a catalog name or `none`. An invalid answer is retried once, then left unlabeled.
- `label user` walks the 60 test rows. It shows no prediction. The user types a skill name, part of a name to
  search, or `none`.

## 3. `review`

- For each train or selection row where Claude and Jev differ (and Jev's pick is still in the catalog), show the
  prompt and both answers in random order, without names. The user picks 1 or 2, types another skill, or types `none`. The answer is stored with
  `labeler: user` and wins over the Claude label.
- Then spot-check 10% of the agreements, with the same blind input as `label user`.
- Report the share of spot checks that changed the label. Above 10%, warn that the Claude labels are weak.
- Ctrl+C stops safely. A rerun continues where it stopped.

## Score

A suggestion exists when the skill is not `none` and the confidence reaches the floor
(`max(global threshold, per-skill floor)`).

| Case | Points |
|---|---|
| Suggestion equals the label | +1 |
| Suggestion differs from the label (also when the label is `none`) | -2 |
| No suggestion | 0 |

The score is the weighted mean of the points. Reports also show precision (correct suggestions / suggestions) and
recall (correct suggestions / rows whose label is a skill). The -2 weight is a constant in one place.

## 4. `tune` (stage 1, no Jev calls)

- Uses the logged prediction and confidence of labeled rows. Rows whose prediction is not in the snapshot are left out.
- For each skill with at least 5 labeled predictions at or above the global threshold in train, try floors from the
  global threshold to 95 in steps of 5. Take the best train score; on a tie, keep the floor closest to the current one.
- Gate: add the changed floors one skill at a time, in order of train gain. Keep a floor only if the selection score
  rises.
- Writes the complete new `skill_min_confidence` map (unchanged floors included) to `proposal.json`.
  Limit: logged predictions come from older catalog versions.

## 5. `optimize` (stage 2)

Each round:

1. Take the train errors under the current descriptions (at most 30, highest weight first).
2. Ask Claude (same safe call) for at most 4 description edits. The input holds the errors, the descriptions of the
   skills involved and the rejected edits.
3. Validate: the skill is in the snapshot, the text is one line of at most 160 characters, and the edit was not
   rejected before.
4. Replay the selection set through Jev with the edits and the stage 1 floors.
5. Keep the edits only if the selection score is strictly higher. Otherwise add them to the rejected list.
6. After a kept round, replay train again to refresh the errors.

- Stop after `--rounds` (default 8), after 3 rejected rounds in a row, or at `--max-calls` (default 8000).
  `--dry-run` prints the estimated number of Jev calls and makes none.
- Cache key: model id, prompt, and the exact batch of names and descriptions. An edit therefore re-runs only the
  batches it touches and the final round. Description edits keep the catalog order, so batches stay the same.
- The cache also fixes the baseline answers, so a candidate and the baseline are compared on the same answers.
  `jev-latest` can change over time; `--fresh` ignores the cache.
- Replay calls `pick()`, with at most 2 prompts in flight. A failed prompt is retried once. If it still fails, the
  round stops with an error. A failure is never scored as "no suggestion".

## 6. `test` and `apply`

- `test` replays the 60 user-labeled rows once with the current config and once with the proposal, and prints score,
  precision, recall and the rows that changed. It records the run. A second run needs `--again` and says the test set
  is no longer clean.
- `apply` prints the config diff, asks for confirmation, copies `config.json` to `.data/skill_router/opt/` as a
  backup, and writes `skill_min_confidence` and `description_overrides` through a temporary file and rename.
  Nothing else changes the live config.
- An override for a skill that is not in the catalog is ignored by `catalog.py`.

## Claude call approval and audit

Added 2026-11-28 after an audit of the first version. It applies to every call from `label claude` and `optimize`.

- Before each attempt (retries included) the command shows purpose, call number and cap, attempt, model, message
  count, characters, program path and endpoint. `y` sends, `v` shows the full prompt, `n` stops, `a` approves the
  rest of this command.
- No interactive terminal, or no answer, means no. There is no flag that skips approval.
- `--max-claude-calls` (default 40) caps sent calls per command. A declined call ends the command; saved labels and
  kept edits stay.
- `.data/skill_router/opt/claude_calls.jsonl` records every attempt, declined ones included: a `decision` line before
  sending and a `result` line after (answer or error, actual model, tokens, list-price estimate, duration, tool
  denials). It holds full prompts and is never rotated. If it cannot be written, no call is made.
- `router_opt audit` lists the calls and totals; `audit --show N` prints one call in full.
- The child process does not get `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `TYPESAFE_API_KEY`. A
  `ANTHROPIC_BASE_URL` other than `https://api.anthropic.com` blocks the call.
- Privacy rules run again before rows are sent for labeling or as optimizer errors.
- Not covered: Jev calls need no approval, and the web page does not show this log. The `.data/` backup export
  includes it.

## Errors

- A missing step (no sample, no labels, no key) ends with one line that names the command to run.
- A `claude` call that fails or returns bad JSON is retried once, then ends the command. Saved work stays.

## Tests

`.venv\Scripts\python.exe -m pytest tests/test_router_opt.py`

Covers: session split without overlap; sample weights; score table; floor tuning and its gate; cache reuse for
untouched batches; edit validation; accept and reject in the loop; call cap; replay failure; override applied in the
catalog; `apply` backup and write.

## Known limits

- 60 test rows give about 13 points of 95% uncertainty on a share near 50%. Only a large gain is visible.
- Labels for train and selection are mostly Claude's opinion.
- Prompts go to Claude for labels and optimization, and to Jev for replay.
- A gain measured on one catalog snapshot can shrink as installed skills change.
