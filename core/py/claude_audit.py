"""Detailed record of every `claude` CLI call made from these hooks and by TokenEconomizer.

    python -m core.py.claude_audit [--source NAME] [--last N] [--show N]

A `start` line is written before the process runs and an `end` line after, so a call that was killed or timed out
still shows. If the start line cannot be written, the call does not run. The log holds full prompts and outputs
in plain text, lives under the git-ignored .data/ and is never rotated.

Standard library only and no package imports: the TokenEconomizer patch loads this file by its path.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOG = os.path.join(ROOT, ".data", "core", "claude_calls.jsonl")
LOCK_WAIT_S = 10.0
LOCK_STALE_S = 30.0


class AuditError(OSError):
    """The audit log cannot be written."""


def _text(value) -> str | None:
    if value is None:
        return None
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _environment(env) -> dict:
    """Where the call goes and how it signs in. Values of keys and tokens are never recorded."""
    base = (env.get("ANTHROPIC_BASE_URL") or "").strip()
    return {
        "endpoint": urlsplit(base).hostname if base else "api.anthropic.com",
        "api_key_set": bool(env.get("ANTHROPIC_API_KEY")),
        "auth_token_set": bool(env.get("ANTHROPIC_AUTH_TOKEN")),
        "parent_session": env.get("CLAUDE_CODE_SESSION_ID"),
        "te_sidecall": env.get("TE_SIDECALL") == "1",
    }


def parse_output(stdout: str | None) -> dict:
    """Model, usage and cost from `--output-format json`; nothing for any other output."""
    try:
        body = json.loads(stdout or "")
        models = list(body.get("modelUsage") or {})
        return {"models": models, "usage": body.get("usage"), "cost_usd": body.get("total_cost_usd"),
                "turns": body.get("num_turns"), "permission_denials": body.get("permission_denials"),
                "claude_session": body.get("session_id"), "is_error": body.get("is_error")}
    except (ValueError, AttributeError, TypeError):
        return {}


class AuditLog:
    def __init__(self, path: str = LOG):
        self.path = path

    def append(self, record: dict):
        """One whole line per call, under a lock file: parallel hooks must not interleave long prompts."""
        line = (json.dumps({"timestamp": time.time(), **record}, default=str) + "\n").encode("utf-8")
        lock = self.path + ".lock"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._acquire(lock)
            try:
                handle = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_BINARY", 0))
                try:
                    view = memoryview(line)
                    while view:
                        view = view[os.write(handle, view):]
                finally:
                    os.close(handle)
            finally:
                os.remove(lock)
        except OSError as e:
            raise AuditError(f"cannot write the Claude audit log {self.path}: {e}") from e

    @staticmethod
    def _acquire(lock: str):
        deadline = time.time() + LOCK_WAIT_S
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return
            except (FileExistsError, PermissionError):  # Windows reports a lock being deleted as PermissionError
                try:
                    if time.time() - os.path.getmtime(lock) > LOCK_STALE_S:
                        os.remove(lock)  # left behind by a killed process
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    raise
                time.sleep(0.02)

    def calls(self) -> list[dict]:
        """One merged record per call, oldest first. Torn lines are skipped."""
        merged = {}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8", errors="replace") as f:
                for raw in f:
                    try:
                        record = json.loads(raw)
                        call = merged.setdefault(record["call_id"], {})
                    except (ValueError, KeyError, TypeError):
                        continue
                    call.setdefault("time", record.get("timestamp", 0))
                    call.update({k: v for k, v in record.items() if k not in ("timestamp", "event")})
        return list(merged.values())


class Call:
    """One started call. `end` records what came back."""

    def __init__(self, log: AuditLog, call_id: str):
        self.log, self.call_id, self.started = log, call_id, time.monotonic()

    def end(self, returncode=None, output=None, stderr=None, ok: bool | None = None, **extra):
        output = _text(output)
        parsed = parse_output(output)
        if ok is None:
            ok = returncode == 0 and not parsed.get("is_error")
        record = {"call_id": self.call_id, "event": "end", "ok": ok, "returncode": returncode,
                  "duration_ms": round((time.monotonic() - self.started) * 1000),
                  "output": output, "stderr": _text(stderr), **parsed, **extra}
        try:
            self.log.append(record)
        except AuditError as e:  # the call already ran: keep its result and say the record is incomplete
            print(f"WARNING: {e}", file=sys.stderr)


def begin(argv: list, *, source: str, purpose: str, input=None, cwd=None, env=None,
          log: AuditLog | None = None, **extra) -> Call:
    """Write the `start` record; raises AuditError (then the caller must not run the command)."""
    call = Call(log or AuditLog(), uuid.uuid4().hex)
    prompt = _text(input)
    call.log.append({
        "call_id": call.call_id, "event": "start", "source": source, "purpose": purpose,
        "argv": [str(a) for a in argv], "cwd": str(cwd or os.getcwd()), "caller": sys.argv, "pid": os.getpid(),
        "input": prompt, "input_chars": len(prompt or ""),
        **_environment(os.environ if env is None else env), **extra,
    })
    return call


def run(argv: list, *, source: str, purpose: str, runner=subprocess.run, log: AuditLog | None = None, **kwargs):
    """`subprocess.run` with a record before and after. Errors are recorded and raised unchanged."""
    call = begin(argv, source=source, purpose=purpose, input=kwargs.get("input"), cwd=kwargs.get("cwd"),
                 env=kwargs.get("env"), log=log, timeout_s=kwargs.get("timeout"))
    try:
        done = runner(argv, **kwargs)
    except BaseException as e:  # timeout and Ctrl+C included
        call.end(ok=False, output=getattr(e, "stdout", None), stderr=getattr(e, "stderr", None),
                 error=f"{type(e).__name__}: {e}")
        raise
    call.end(done.returncode, done.stdout, done.stderr)
    return done


def listing(calls: list[dict]) -> str:
    """One line per call, numbered by position in the whole log, then totals. No prompt text."""
    if not calls:
        return "No Claude calls recorded."
    lines = []
    for call in calls:
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(call["time"]))
        state = {True: "ok", False: "FAILED"}.get(call.get("ok"), "no end")
        cost = call.get("cost_usd") or 0
        lines.append(f"{call.get('number', '-'):>4}  {when}  {call.get('source', '?'):<14} "
                     f"{str(call.get('purpose', '?'))[:28]:<28} {state:<6} in {call.get('input_chars', 0):<7}"
                     f"${cost:.4f}  {','.join(call.get('models') or [])}")
    lines.append(f"Calls {len(calls)}, failed {sum(c.get('ok') is False for c in calls)}, "
                 f"without end {sum(c.get('ok') is None for c in calls)}, "
                 f"estimated list price ${sum(c.get('cost_usd') or 0 for c in calls):.4f}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, log: AuditLog | None = None) -> int:
    parser = argparse.ArgumentParser(prog="claude_audit", description="Recorded claude CLI calls.")
    parser.add_argument("--source", help="router_opt, te_patch or tokeneconomizer")
    parser.add_argument("--last", type=int, default=50, help="how many calls to list (0 = all)")
    parser.add_argument("--show", type=int, metavar="N", help="print call N in full")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    calls = [{**c, "number": n} for n, c in enumerate((log or AuditLog()).calls(), 1)]
    if args.show is not None:
        if not 0 < args.show <= len(calls):
            print(f"No call {args.show}; {len(calls)} recorded.")
            return 1
        call = calls[args.show - 1]
        blocks = ("input", "output", "stderr")
        print(json.dumps({k: v for k, v in call.items() if k not in blocks}, indent=2, ensure_ascii=False))
        for key in blocks:
            if call.get(key):
                print(f"\n--- {key} ---\n{call[key]}")
        return 0
    if args.source:
        calls = [c for c in calls if c.get("source") == args.source]
    print(listing(calls[-args.last:] if args.last > 0 else calls))
    return 0


if __name__ == "__main__":
    sys.exit(main())
