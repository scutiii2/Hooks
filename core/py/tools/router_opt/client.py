"""One headless agent CLI call that returns schema-checked JSON. Claude and Codex share everything but the
command line and the reply format.

Calls run without asking. Every attempt is written to the shared audit log (core/py/claude_audit.py).
"""
import json
import os
import shutil
import subprocess
import tempfile
from abc import ABC, abstractmethod
from urllib.parse import urlsplit

from ... import claude_audit
from .store import OptError

# Keys of either vendor would switch a call to API billing; the Jev key is nobody's business here.
REMOVED_ENV = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "TYPESAFE_API_KEY"}
ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError)


class CallBlocked(OptError):
    """The call may not be made: call cap reached or a foreign endpoint."""


class AgentClient(ABC):
    name = ""  # the program, and the labeler name of its labels
    base_url_env = ""  # a variable that redirects this program's calls
    api_hosts: tuple = ()  # where it may point

    def __init__(self, model: str | None, purpose: str, max_calls: int = 40, runner=subprocess.run,
                 timeout: int = 300, environ=None, log=None):
        self.environ = os.environ if environ is None else environ
        self.model = model or self.default_model()  # may read the environment
        self.purpose = purpose
        self.max_calls, self.runner, self.timeout = max_calls, runner, timeout
        self.log = log or claude_audit.AuditLog()
        self.executable = shutil.which(self.name) or self.name
        self.calls = 0

    @abstractmethod
    def default_model(self) -> str | None:
        """The model used when none is asked for."""

    @abstractmethod
    def command(self, schema: dict, workdir: str) -> list[str]:
        """The argv; the prompt goes through stdin. May write files into the empty `workdir`."""

    @abstractmethod
    def _answer(self, done) -> dict:
        """The JSON answer of a finished process; ValueError when there is none."""

    def ask(self, prompt: str, schema: dict, items: int = 0) -> dict:
        """`items`: how many logged messages the prompt carries (recorded)."""
        error = ""
        for attempt in (1, 2):
            if self.calls >= self.max_calls:
                raise CallBlocked(f"Agent call cap of {self.max_calls} reached (--max-agent-calls).")
            env = {k: v for k, v in self.environ.items() if k.upper() not in REMOVED_ENV}
            # An empty folder: no project files in reach.
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as empty:
                command = self.command(schema, empty)
                call = self._begin(command, schema, prompt, env, empty, items=items, attempt=attempt)
                done = None
                try:
                    done = self.runner(command, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", cwd=empty, env=env, timeout=self.timeout)
                    answer = self._answer(done)
                except ERRORS as e:
                    error = str(e)
                    self._end(call, done, ok=False, error=error[:2000])
                    continue
                except KeyboardInterrupt:
                    self._end(call, done, ok=False, error="interrupted")
                    raise
            self._end(call, done, ok=True, answer=answer)
            return answer
        raise OptError(f"{self.name} call failed twice: {error[:300]}")

    def _begin(self, command: list, schema: dict, prompt: str, env: dict, cwd: str, **details):
        """Check the endpoint and write the `start` record; without a record there is no call."""
        base = env.get(self.base_url_env, "").strip()
        parts = urlsplit(base)
        blocked = bool(base) and (parts.scheme != "https" or parts.hostname not in self.api_hosts)
        try:
            call = claude_audit.begin(command, source="router_opt", program=self.name, purpose=self.purpose,
                                      input=prompt, cwd=cwd, env=env, log=self.log, model_requested=self.model,
                                      schema=schema, blocked=blocked, **details)
        except claude_audit.AuditError as e:
            raise OptError(f"{e}. No call is made without a record.") from e
        if blocked:
            self._end(call, None, ok=False, error="blocked: foreign endpoint, nothing sent")
            raise CallBlocked(f"{self.base_url_env} points to {parts.hostname}, not to {self.api_hosts[0]}. "
                              "Nothing sent.")
        self.calls += 1
        return call

    @staticmethod
    def _end(call, done, **outcome):
        call.end(getattr(done, "returncode", None), getattr(done, "stdout", None),
                 getattr(done, "stderr", None), **outcome)
