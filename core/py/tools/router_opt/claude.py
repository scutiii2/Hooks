"""One headless Claude call with no tools, hooks, skills or CLAUDE.md, returning schema-checked JSON.

Calls run without asking. Every attempt is written to the shared audit log (core/py/claude_audit.py).
"""
import json
import os
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from ... import claude_audit
from .store import OptError

API_HOST = "api.anthropic.com"
# The first two would switch the call to API billing; the third is the Jev key, which Claude does not need.
REMOVED_ENV = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TYPESAFE_API_KEY"}
ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError)


class CallBlocked(OptError):
    """The call may not be made: call cap reached or a foreign endpoint."""


class ClaudeClient:
    def __init__(self, model: str, purpose: str, max_calls: int = 40, runner=subprocess.run,
                 timeout: int = 300, environ=None, log=None):
        self.model, self.purpose = model, purpose
        self.max_calls, self.runner, self.timeout = max_calls, runner, timeout
        self.environ = os.environ if environ is None else environ
        self.log = log or claude_audit.AuditLog()
        self.executable = shutil.which("claude") or "claude"
        self.calls = 0

    def command(self, schema: dict) -> list[str]:
        # --safe-mode disables hooks, so the router never logs these calls (--bare would drop the sign-in).
        return [self.executable, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
                "--no-session-persistence", "--output-format", "json",
                "--json-schema", json.dumps(schema), "--model", self.model]

    def ask(self, prompt: str, schema: dict, items: int = 0) -> dict:
        """`items`: how many logged messages the prompt carries (recorded)."""
        error = ""
        for attempt in (1, 2):
            if self.calls >= self.max_calls:
                raise CallBlocked(f"Claude call cap of {self.max_calls} reached (--max-claude-calls).")
            env = {k: v for k, v in self.environ.items() if k.upper() not in REMOVED_ENV}
            with tempfile.TemporaryDirectory() as empty:  # no project files in reach
                call = self._begin(schema, prompt, env, empty, items=items, attempt=attempt)
                try:
                    answer, done = self._send(prompt, schema, env, empty)
                except ERRORS as e:
                    error = str(e)
                    done = getattr(e, "done", None)
                    self._end(call, done, ok=False, error=error[:2000])
                    continue
                except KeyboardInterrupt:
                    self._end(call, None, ok=False, error="interrupted")
                    raise
            self._end(call, done, ok=True, answer=answer)
            return answer
        raise OptError(f"claude call failed twice: {error[:300]}")

    def _begin(self, schema: dict, prompt: str, env: dict, cwd: str, **details):
        """Check the endpoint and write the `start` record; without a record there is no call."""
        base = env.get("ANTHROPIC_BASE_URL", "").strip()
        parts = urlsplit(base or f"https://{API_HOST}")
        blocked = parts.scheme != "https" or parts.hostname != API_HOST
        try:
            call = claude_audit.begin(self.command(schema), source="router_opt", purpose=self.purpose, input=prompt,
                                      cwd=cwd, env=env, log=self.log, model_requested=self.model,
                                      blocked=blocked, **details)
        except claude_audit.AuditError as e:
            raise OptError(f"{e}. No call is made without a record.") from e
        if blocked:
            self._end(call, None, ok=False, error="blocked: foreign endpoint, nothing sent")
            raise CallBlocked(f"ANTHROPIC_BASE_URL points to {parts.hostname}, not https://{API_HOST}. Nothing sent.")
        self.calls += 1
        return call

    @staticmethod
    def _end(call, done, **outcome):
        call.end(getattr(done, "returncode", None), getattr(done, "stdout", None),
                 getattr(done, "stderr", None), **outcome)

    def _send(self, prompt: str, schema: dict, env: dict, cwd: str):
        """(answer, finished process). An error after the process ran carries it as `done`."""
        done = self.runner(self.command(schema), input=prompt, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=cwd, env=env, timeout=self.timeout)
        try:
            return self._answer(done), done
        except ERRORS as e:
            e.done = done
            raise

    @staticmethod
    def _answer(done) -> dict:
        try:
            body = json.loads(done.stdout)
        except ValueError:
            body = None
        if done.returncode:
            raise ValueError(body.get("result") if isinstance(body, dict) else
                             done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}")
        if body is None:
            raise ValueError("claude did not return JSON")
        if body.get("is_error"):
            raise ValueError(str(body.get("result")))
        answer = body.get("structured_output") or json.loads(body["result"])
        if not isinstance(answer, dict):
            raise ValueError("answer is not a JSON object")
        return answer
