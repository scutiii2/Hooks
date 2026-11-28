"""Files the optimizer reads and writes, all under .data/ and .memory/ (git-ignored)."""
import json
import os

from ... import paths
from ...training_log import JsonlLog


class OptError(Exception):
    """Ends a command with one line for the user."""


def write_json(path: str, data):
    """Atomic write: a stopped command never leaves half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(temp, path)


class OptStore:
    def __init__(self, data_dir: str | None = None, memory_dir: str | None = None, host: str = "claude"):
        """Each router host (whose prompts and catalog are tuned) has its own files."""
        self.host = host
        suffix = "" if host == "claude" else f"-{host}"
        self.data = data_dir or os.path.join(paths.DATA, "skill_router", "opt" + suffix)
        memory = memory_dir or os.path.join(paths.MEMORY, "skill_router")
        self.catalog_path = os.path.join(self.data, "catalog.json")
        self.sample_path = os.path.join(self.data, "sample.jsonl")
        self.proposal_path = os.path.join(self.data, "proposal.json")
        self.report_path = os.path.join(self.data, "test_report.json")
        self.cache = JsonlLog(os.path.join(self.data, "cache.jsonl"))
        self.labels = JsonlLog(os.path.join(memory, f"opt_labels{suffix.replace('-', '_')}.jsonl"))

    @staticmethod
    def _require(path: str, step: str):
        if not os.path.exists(path):
            raise OptError(f"Missing {os.path.basename(path)}. Run: router_opt {step}")

    def _read_json(self, path: str, step: str):
        self._require(path, step)
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def catalog(self) -> list[tuple[str, str]]:
        return [(name, text) for name, text in self._read_json(self.catalog_path, "sample")]

    def sample(self) -> list[dict]:
        self._require(self.sample_path, "sample")
        return JsonlLog(self.sample_path).read_all()

    def write_sample(self, rows: list[dict], catalog: list):
        write_json(self.catalog_path, [list(skill) for skill in catalog])
        temp = f"{self.sample_path}.{os.getpid()}.tmp"
        with open(temp, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(row) + "\n" for row in rows)
        os.replace(temp, self.sample_path)

    def proposal(self) -> dict:
        return self._read_json(self.proposal_path, "tune")

    def write_proposal(self, proposal: dict):
        write_json(self.proposal_path, proposal)
