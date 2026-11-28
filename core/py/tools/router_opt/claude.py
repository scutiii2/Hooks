"""Claude command line and reply format. No tools, hooks, skills or CLAUDE.md."""
import json

from .client import AgentClient, CallBlocked

__all__ = ["CallBlocked", "ClaudeClient"]


class ClaudeClient(AgentClient):
    name = "claude"
    base_url_env = "ANTHROPIC_BASE_URL"
    api_hosts = ("api.anthropic.com",)

    def default_model(self) -> str:
        return "sonnet"

    def command(self, schema: dict, workdir: str) -> list[str]:
        # --safe-mode disables hooks, so the router never logs these calls (--bare would drop the sign-in).
        return [self.executable, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
                "--no-session-persistence", "--output-format", "json",
                "--json-schema", json.dumps(schema), "--model", self.model]

    def _answer(self, done) -> dict:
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
