"""One headless Claude call with no tools, hooks, skills or CLAUDE.md, returning schema-checked JSON.

Every attempt needs the user's approval and is written to the audit log.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from urllib.parse import urlsplit

from .approval import CallDenied
from .store import OptError

API_HOST = "api.anthropic.com"
# The first two would switch the call to API billing; the third is the Jev key, which Claude does not need.
REMOVED_ENV = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "TYPESAFE_API_KEY"}
ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError)


class ClaudeClient:
    def __init__(self, model: str, approver, audit, purpose: str, max_calls: int = 40,
                 runner=subprocess.run, timeout: int = 300, environ=None):
        self.model, self.approver, self.audit, self.purpose = model, approver, audit, purpose
        self.max_calls, self.runner, self.timeout = max_calls, runner, timeout
        self.environ = os.environ if environ is None else environ
        self.executable = shutil.which("claude") or "claude"
        self.calls = 0

    def command(self, schema: dict) -> list[str]:
        # --safe-mode disables hooks, so the router never logs these calls (--bare would drop the sign-in).
        return [self.executable, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
                "--no-session-persistence", "--output-format", "json",
                "--json-schema", json.dumps(schema), "--model", self.model]

    def ask(self, prompt: str, schema: dict, items: int = 0) -> dict:
        """`items`: how many logged messages the prompt carries (shown and recorded)."""
        error = ""
        for attempt in (1, 2):
            call_id = self._gate(prompt, schema, items, attempt)
            details, started = {}, time.monotonic()
            try:
                answer = self._send(prompt, schema, details)
            except ERRORS as e:
                error = str(e)
                self._result(call_id, started, details, ok=False, error=error[:2000])
                continue
            except KeyboardInterrupt:
                self._result(call_id, started, details, ok=False, error="interrupted")
                raise
            self._result(call_id, started, details, ok=True, answer=answer)
            return answer
        raise OptError(f"claude call failed twice: {error[:300]}")

    def _endpoint(self) -> str:
        return self.environ.get("ANTHROPIC_BASE_URL", "").strip() or f"https://{API_HOST}"

    def _gate(self, prompt: str, schema: dict, items: int, attempt: int) -> str:
        """Cap, endpoint check, approval and the `decision` record. Returns the call id."""
        if self.calls >= self.max_calls:
            raise CallDenied(f"Claude call cap of {self.max_calls} reached (--max-claude-calls).")
        endpoint = self._endpoint()
        parts = urlsplit(endpoint)
        allowed = parts.scheme == "https" and parts.hostname == API_HOST
        summary = (f"Claude call {self.calls + 1} of at most {self.max_calls}: {self.purpose}, attempt {attempt}\n"
                   f"  model {self.model}  messages {items}  characters {len(prompt)}\n"
                   f"  program {self.executable}\n  endpoint {parts.hostname}")
        decision = self.approver.approve(summary, prompt) if allowed else "denied"
        call_id = uuid.uuid4().hex
        self._write({
            "call_id": call_id, "event": "decision", "decision": decision, "purpose": self.purpose,
            "attempt": attempt, "items": items, "model_requested": self.model, "program": self.executable,
            "endpoint": parts.hostname, "flags": self.command(schema)[1:], "prompt_chars": len(prompt),
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8", "replace")).hexdigest(), "prompt": prompt,
        })
        if not allowed:
            raise CallDenied(f"ANTHROPIC_BASE_URL points to {parts.hostname}, not https://{API_HOST}. Nothing sent.")
        if decision == "denied":
            raise CallDenied("Claude call not approved. Nothing sent; saved work stays.")
        self.calls += 1
        return call_id

    def _write(self, record: dict):
        try:
            self.audit.append(record)
        except OSError as e:
            raise OptError(f"Cannot write the Claude audit log, so no call is made: {e}") from e

    def _result(self, call_id: str, started: float, details: dict, **outcome):
        self._write({"call_id": call_id, "event": "result",
                     "duration_ms": round((time.monotonic() - started) * 1000), **details, **outcome})

    def _send(self, prompt: str, schema: dict, details: dict) -> dict:
        env = {k: v for k, v in self.environ.items() if k.upper() not in REMOVED_ENV}
        with tempfile.TemporaryDirectory() as empty:  # no project files in reach
            done = self.runner(self.command(schema), input=prompt, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", cwd=empty, env=env, timeout=self.timeout)
        details.update(returncode=done.returncode, stderr=done.stderr[:2000])
        try:
            body = json.loads(done.stdout)
            details.update(models=list(body.get("modelUsage") or {}), usage=body.get("usage"),
                           cost_usd=body.get("total_cost_usd"), turns=body.get("num_turns"),
                           permission_denials=body.get("permission_denials"), session_id=body.get("session_id"))
        except (ValueError, AttributeError, TypeError):
            details["stdout"] = done.stdout[:2000]
            body = None
        if done.returncode:
            raise ValueError((body or {}).get("result") if isinstance(body, dict) else
                             done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}")
        if body is None:
            raise ValueError("claude did not return JSON")
        if body.get("is_error"):
            raise ValueError(str(body.get("result")))
        answer = body.get("structured_output") or json.loads(body["result"])
        if not isinstance(answer, dict):
            raise ValueError("answer is not a JSON object")
        return answer
