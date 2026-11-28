"""Record of every Claude call: a `decision` line before sending, a `result` line after.

It holds full prompts (your logged messages), stays under the git-ignored .data/ and is never rotated.
"""
import time

from ...training_log import JsonlLog


class AuditLog(JsonlLog):
    def _rotate(self):
        pass  # an audit log keeps every call

    def calls(self) -> list[dict]:
        """One merged record per call, oldest first."""
        merged = {}
        for record in self.read_all():
            call = merged.setdefault(record["call_id"], {})
            call.update({k: v for k, v in record.items() if k != "timestamp"})
            call.setdefault("time", record["timestamp"])
        return list(merged.values())


def listing(calls: list[dict]) -> str:
    if not calls:
        return "No Claude calls recorded."
    lines = []
    for number, call in enumerate(calls, 1):
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(call["time"]))
        state = {True: "ok", False: "FAILED"}.get(call.get("ok"), "-" if call["decision"] == "denied" else "no result")
        models = ",".join(call.get("models") or []) or call["model_requested"]
        lines.append(f"{number:>3}  {when}  {call['purpose']:<8} {call['decision']:<13} {state:<9} "
                     f"items {call['items']:<3} chars {call['prompt_chars']:<6} "
                     f"${call.get('cost_usd') or 0:.4f}  {models}")
    sent = [c for c in calls if c["decision"] != "denied"]
    lines.append(f"Sent {len(sent)}, declined {len(calls) - len(sent)}, "
                 f"failed {sum(c.get('ok') is False for c in calls)}, "
                 f"estimated list price ${sum(c.get('cost_usd') or 0 for c in calls):.4f}")
    return "\n".join(lines)
