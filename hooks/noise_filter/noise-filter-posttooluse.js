#!/usr/bin/env node
'use strict';

// Codex PostToolUse hook (matcher: Bash). Codex runs pwsh on Windows and rewrites a command only together with an
// auto-approval, so the command is left alone: after a noisy one, its result is replaced by the trimmed output
// (`continue: false` makes Codex show `reason` to the model in place of the result; the turn goes on).

const { logRun } = require('../../core/js/runlog');
const { filter } = require('./noise-filter');
const { isNoisy, label } = require('./noise-filter-pretooluse');

// shortcut: Codex cuts a hook message over about 2,500 tokens to its head and tail, which could lose the error lines,
// so a longer trimmed text leaves the result alone; raise this if Codex lifts the limit.
const MAX_CHARS = 8000;
const EXIT = /^\s*(?:exit code|process exited with code)[:\s]+(-?\d+)/im;

const started = Date.now();

// The result's text and exit code (null when it names none), whatever shape the tool returned.
function result(response) {
  if (typeof response === 'string') {
    const found = EXIT.exec(response.slice(0, 400));
    return { text: response, code: found ? Number(found[1]) : null };
  }
  if (!response || typeof response !== 'object') return { text: '', code: null };
  const text = ['stdout', 'output', 'stderr', 'content']
    .map((key) => response[key]).filter((v) => typeof v === 'string' && v).join('\n');
  const code = [response.exit_code, response.exitCode, response.metadata?.exit_code].find(Number.isInteger);
  return { text, code: code ?? result(text).code };
}

function handle(input) {
  const command = input?.tool_input?.command;
  const log = (outcome, extra) => logRun('noise_filter', {
    event: 'PostToolUse', matcher: 'Bash', host: 'codex', session_id: input?.session_id, outcome, ...extra,
  }, started);
  if (input?.tool_name !== 'Bash' || typeof command !== 'string' || !isNoisy(command)) {
    return log('skipped', { reason: 'not noisy' });
  }
  const response = input.tool_response;
  const { text, code } = result(response);
  // The shape is logged (key names only) because Codex does not document it.
  const shape = response && typeof response === 'object' ? Object.keys(response).join(',') : typeof response;
  if (!text) return log('skipped', { reason: 'no output text', response: shape });
  // An unknown exit code counts as a failure, so up to 200 lines stay whole.
  const trimmed = filter(text, code !== 0);
  const details = {
    command: label(command), exit_code: code, response: shape, lines_in: trimmed.total, lines_kept: trimmed.kept,
  };
  if (trimmed.kept >= trimmed.total) return log('passthrough', details);
  if (trimmed.text.length > MAX_CHARS) return log('skipped', { ...details, reason: 'trimmed text too long' });
  const head = `[noise-filter] The command ran${code === null ? '' : ` (exit code ${code})`}. `
    + 'Its output is trimmed below; send it to a file to see all of it.';
  process.stdout.write(JSON.stringify({
    continue: false, stopReason: 'noise-filter trimmed the output', reason: `${head}\n${trimmed.text}`,
  }));
  return log('trimmed', { ...details, bytes_in: Buffer.byteLength(text), bytes_out: Buffer.byteLength(trimmed.text) });
}

const chunks = [];
process.stdin.on('data', (d) => chunks.push(d));
process.stdin.on('end', () => {
  try {
    handle(JSON.parse(Buffer.concat(chunks).toString('utf8')));
  } catch {
    // fail open: the model keeps the full output
  }
});
