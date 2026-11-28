"""The Review page of the local web view (core/py/tools/web.py): what to ask the user, and saving answers.

Same queue and label files as `router_opt review` and `label user`. Answers stay blind: a response never says
which option came from which agent or from Jev, and spot checks and test rows get no options at all.
"""
import threading

from .labeling import SPOT_SHARE, Labels, review_queue, spot_changes, via_of
from .store import OptError, OptStore

HOSTS = ("claude", "codex")
MODES = ("review", "test")
_SAVING = threading.Lock()  # the server is threaded; one answer is appended at a time


def _open(host: str, mode: str):
    """The queue of one host and mode, with its labels and catalog; OptError for an unknown choice."""
    if host not in HOSTS or mode not in MODES:
        raise OptError("Unknown host or set.")
    store = OptStore(host=host)
    rows, catalog, labels = store.sample(), dict(store.catalog()), Labels(store.labels)
    if mode == "test":
        items = [{"row": r, "kind": "test", "options": []} for r in rows if r["split"] == "test"]
    else:
        items = review_queue(rows, labels, set(catalog))
    return items, labels, catalog


def _spot(labels: Labels) -> dict:
    changed, total = spot_changes(labels)
    return {"changed": changed, "total": total, "weak": bool(total) and changed / total > SPOT_SHARE}


def queue(host: str, mode: str) -> dict:
    items, labels, catalog = _open(host, mode)
    answers = labels.by("user")
    return {"items": [{"id": i["row"]["id"], "text": i["row"]["text"], "kind": i["kind"],
                       "options": [o for o in i["options"] if o != "none"],  # the page always offers "none"
                       "answer": answers.get(i["row"]["id"])} for i in items],
            "skills": catalog, "spot": _spot(labels)}


def save(host: str, mode: str, row_id, skills) -> dict:
    """Store the user's answer for a queued row; nothing is trusted from the page but the choice itself."""
    with _SAVING:
        items, labels, catalog = _open(host, mode)
        item = next((i for i in items if i["row"]["id"] == row_id), None)
        if item is None:
            raise OptError("That row is not in this queue. Reload the page.")
        if not isinstance(skills, list) or not skills or not all(isinstance(s, str) for s in skills):
            raise OptError("Pick at least one skill, or none.")
        picked = list(dict.fromkeys(skills))
        unknown = [s for s in picked if s != "none" and s not in catalog]
        if unknown:
            raise OptError(f"Not in the catalog: {', '.join(unknown)[:200]}")
        if len(picked) > 1 and "none" in picked:
            raise OptError('"none" cannot be combined with a skill.')
        answer = picked[0] if len(picked) == 1 else picked
        labels.add(item["row"]["id"], answer, "user", "test" if mode == "test" else via_of(item["kind"]))
        return {"answer": answer, "spot": _spot(labels)}
