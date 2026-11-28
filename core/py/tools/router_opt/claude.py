"""One headless Claude call with no tools, hooks, skills or CLAUDE.md, returning schema-checked JSON."""
import json
import shutil
import subprocess
import tempfile

from .store import OptError


class ClaudeClient:
    def __init__(self, model: str = "sonnet", runner=subprocess.run, timeout: int = 300):
        self.model = model
        self.runner = runner
        self.timeout = timeout

    def command(self, schema: dict) -> list[str]:
        # --safe-mode disables hooks, so the router never logs these calls (--bare would drop the sign-in).
        return [shutil.which("claude") or "claude", "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
                "--no-session-persistence", "--output-format", "json",
                "--json-schema", json.dumps(schema), "--model", self.model]

    def ask(self, prompt: str, schema: dict) -> dict:
        error = ""
        for _ in range(2):
            try:
                return self._once(prompt, schema)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as e:
                error = str(e)
        raise OptError(f"claude call failed twice: {error[:300]}")

    def _once(self, prompt: str, schema: dict) -> dict:
        with tempfile.TemporaryDirectory() as empty:  # no project files in reach
            done = self.runner(self.command(schema), input=prompt, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", cwd=empty, timeout=self.timeout)
        if done.returncode:
            raise ValueError(done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}")
        body = json.loads(done.stdout)
        if body.get("is_error"):
            raise ValueError(str(body.get("result")))
        answer = body.get("structured_output") or json.loads(body["result"])
        if not isinstance(answer, dict):
            raise ValueError("answer is not a JSON object")
        return answer
