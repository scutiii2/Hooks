"""Run prompts through the real picker, with Jev answers cached per exact batch and a call cap."""
import hashlib
import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from hooks.skill_router.picker import SkillPicker

from ... import provider
from ...classifiers import ClassifierError, JevClassifier
from .store import OptError

TIMEOUT = 10.0


class CallCapReached(Exception):
    pass


class CachedAsk:
    """Same prompt and same batch give the same answer, so a baseline and a candidate compare fairly."""

    def __init__(self, log, ask=provider.pick_skill, max_calls: int = 8000, fresh: bool = False):
        self.log, self.ask, self.max_calls = log, ask, max_calls
        self.calls = 0
        # shortcut: jev-latest can change behind the cache; `--fresh` ignores old answers.
        self.known = {} if fresh else {r["key"]: r["result"] for r in log.read_all(with_backup=True)}
        self._lock = threading.Lock()

    def __call__(self, request: str, skills: list, timeout: float = TIMEOUT) -> dict:
        raw = json.dumps([JevClassifier.MODEL_ID, request, [list(s) for s in skills]])
        key = hashlib.sha256(raw.encode()).hexdigest()
        with self._lock:
            if key in self.known:
                return dict(self.known[key])
            if self.calls >= self.max_calls:
                raise CallCapReached(f"Jev call cap of {self.max_calls} reached")
            self.calls += 1
        result = self.ask(request, skills, timeout=timeout)
        with self._lock:
            self.known[key] = dict(result)
            self.log.append({"key": key, "result": result})
        return dict(result)


class Replayer:
    def __init__(self, ask, batch_size: int, workers: int = 2):
        self.ask, self.batch_size, self.workers = ask, batch_size, workers

    def calls_per_prompt(self, skill_count: int) -> int:
        """Most Jev calls one prompt needs: every batch plus the final round."""
        return 1 if skill_count <= self.batch_size else math.ceil(skill_count / self.batch_size) + 1

    def run(self, rows: list, catalog: list) -> dict:
        picker = SkillPicker(skills=catalog, batch_size=self.batch_size, ask=self.ask)
        pool = ThreadPoolExecutor(max_workers=self.workers)
        try:
            futures = {pool.submit(self._one, picker, row["text"]): row["id"] for row in rows}
            return {futures[done]: done.result() for done in as_completed(futures)}
        finally:
            pool.shutdown(wait=True, cancel_futures=True)  # after an error, spend no more calls

    @staticmethod
    def _one(picker: SkillPicker, text: str) -> dict:
        error = None
        for _ in range(2):
            try:
                return picker.pick(text, timeout=TIMEOUT)
            except ClassifierError as e:
                error = e
        raise OptError(f"Jev failed twice: {error}")
