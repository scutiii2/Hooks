"""Codex command line and reply format: read-only, tools and hooks off, no saved session, no user config."""
import json
import os
import tomllib

from .client import AgentClient

# Logged prompts are untrusted text, so the model gets nothing it could act with.
DISABLED = ("hooks", "shell_tool", "unified_exec", "view_image", "multi_agent", "apps", "plugins", "browser_use",
            "computer_use", "image_generation", "in_app_browser", "goals", "skill_search", "tool_suggest",
            "sleep_tool")
PASSIVE_ITEMS = {"agent_message", "reasoning", "todo_list", "error"}


class CodexClient(AgentClient):
    name = "codex"
    base_url_env = "OPENAI_BASE_URL"
    api_hosts = ("api.openai.com", "chatgpt.com")

    def default_model(self) -> str | None:
        """The model in the user's config. The call ignores that file, so it is passed (and recorded) here."""
        home = self.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
        try:
            with open(os.path.join(home, "config.toml"), "rb") as f:
                return tomllib.load(f).get("model")
        except (OSError, tomllib.TOMLDecodeError):
            return None

    def command(self, schema: dict, workdir: str) -> list[str]:
        path = os.path.join(workdir, "schema.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(schema, f)
        command = [self.executable, "exec", "--json", "--ephemeral", "-s", "read-only", "--skip-git-repo-check",
                   "--ignore-user-config", "--ignore-rules", "--output-schema", path]
        for feature in DISABLED:
            command += ["--disable", feature]
        if self.model:
            command += ["-m", self.model]
        return command + ["-"]  # the prompt comes from stdin

    def _answer(self, done) -> dict:
        events = []
        for line in done.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        failures = [e for e in events if e.get("type") in ("turn.failed", "error")]
        if done.returncode or failures:
            detail = failures[-1] if failures else (done.stderr.strip()[-500:] or f"exit {done.returncode}")
            raise ValueError(detail if isinstance(detail, str) else json.dumps(detail)[:500])
        items = [e.get("item") or {} for e in events if str(e.get("type", "")).startswith("item.")]
        acted = sorted({str(i.get("type")) for i in items} - PASSIVE_ITEMS)
        if acted:
            raise ValueError(f"codex used a tool ({', '.join(acted)}); the answer is refused")
        replies = [i.get("text") for i in items if i.get("type") == "agent_message" and i.get("text")]
        if not replies:
            raise ValueError("codex returned no message")
        answer = json.loads(replies[-1])
        if not isinstance(answer, dict):
            raise ValueError("answer is not a JSON object")
        return answer
