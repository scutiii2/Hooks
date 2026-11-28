"""Offline tests for the skill router optimizer: fake classifier, fake Claude, temp folders."""
import json
import os
import subprocess

import pytest

from core.py import config
from hooks.skill_router import catalog
from hooks.skill_router.picker import SkillPicker


def test_override_replaces_description_and_ignores_unknown(monkeypatch):
    monkeypatch.setattr(config, "get_description_overrides", lambda: {"simplify": "new text", "ghost": "x"})
    found = dict(catalog.load_skills())
    assert found["simplify"] == "new text" and "ghost" not in found


def test_picker_uses_injected_ask():
    seen = []

    def ask(request, skills, timeout=5.0):
        seen.append(skills)
        return {"skill": "b", "confidence": 90, "provider": "fake"}

    picker = SkillPicker(skills=[("a", "x"), ("b", "y")], batch_size=20, ask=ask)
    assert picker.pick("hello there")["skill"] == "b" and len(seen) == 1


from core.py.tools.router_opt.sampling import build_sample, canonical, eligible
from core.py.tools.router_opt.scoring import Floors, Outcome, outcomes, score


def _log_rows(count=900):
    kinds = [("use", 90), ("fallback", 45), ("fallback", 10)]
    return [{"timestamp": float(i), "session_id": f"s{i // 3}", "input_text": f"handle this task number {i}",
             "predicted_skill": "alpha", "decision": kinds[i % 3][0], "confidence": kinds[i % 3][1]}
            for i in range(count)]


def test_score_table():
    items = [Outcome("a", "a", 90), Outcome("none", "b", 90), Outcome("a", "a", 10)]
    result = score(items, Floors(60, {}))
    assert result.points == pytest.approx(-1 / 3)
    assert result.precision == 0.5 and result.recall == 0.5
    assert score(items, Floors(60, {"b": 95})).points == pytest.approx(1 / 3)


def test_outcomes_use_log_or_replay_and_skip_unlabeled():
    rows = [{"id": 1, "predicted": "a", "confidence": 70, "weight": 2.0},
            {"id": 2, "predicted": "a", "confidence": 70, "weight": 1.0}]
    assert outcomes(rows, {1: "a"}) == [Outcome("a", "a", 70, 2.0)]
    assert outcomes(rows, {1: "a"}, {1: {"skill": "b", "confidence": 5}}) == [Outcome("a", "b", 5, 2.0)]


def test_eligible_drops_codex_private_long_and_duplicates():
    base = {"predicted_skill": "alpha", "confidence": 5, "decision": "fallback"}
    texts = ["build the report page now", "build the report page now", "my password is in that file", "x" * 500]
    rows = [{**base, "timestamp": float(i), "input_text": text} for i, text in enumerate(texts)]
    rows.append({**base, "timestamp": 9.0, "input_text": "codex only request here", "host": "codex"})
    assert [r["id"] for r in eligible(rows, {"p:alpha"}, 400)] == [1.0]
    assert canonical("alpha", {"p:alpha"}) == "p:alpha"


def test_sample_splits_by_session_and_weights_back_to_traffic():
    rows = build_sample(_log_rows(), {"alpha"}, Floors(60, {}), 400, seed=0)
    by_split = {s: [r for r in rows if r["split"] == s] for s in ("train", "selection", "test")}
    assert [len(by_split[s]) for s in by_split] == [200, 100, 60]
    sessions = [{r["session"] for r in part} for part in by_split.values()]
    assert not sessions[0] & sessions[1] and not (sessions[0] | sessions[1]) & sessions[2]
    assert sum(r["weight"] for r in by_split["train"]) == pytest.approx(480)
    assert sum(r["weight"] for r in by_split["selection"]) == pytest.approx(240)
    assert min(r["id"] for r in by_split["test"]) >= 720  # the newest 20% of sessions
    assert rows == build_sample(_log_rows(), {"alpha"}, Floors(60, {}), 400, seed=0)


from core.py.claude_audit import AuditLog
from core.py.tools.router_opt.claude import CallBlocked, ClaudeClient
from core.py.tools.router_opt.labeling import Labels, ask_skill, label_user, label_with_claude, review
from core.py.tools.router_opt.store import OptError, OptStore


def _store(tmp_path):
    return OptStore(str(tmp_path / "data"), str(tmp_path / "memory"))


def _sample_row(row_id, split="train", predicted="a", text="do the thing now"):
    return {"id": row_id, "split": split, "predicted": predicted, "confidence": 90, "weight": 1.0,
            "text": text, "session": f"s{row_id}", "stratum": "use"}


class _Claude:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def ask(self, prompt, schema, items=0):
        self.prompts.append(prompt)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


GOOD = json.dumps({"is_error": False, "structured_output": {"ok": 1}, "total_cost_usd": 0.01,
                   "modelUsage": {"model-x": {}}})


def _client(tmp_path, runs, bodies=(GOOD,), environ=None, **kwargs):
    """A client whose runner records into `runs` and returns `bodies` in turn (the last one repeats)."""

    def runner(command, **options):
        runs.append((command, options))
        body = bodies[min(len(runs), len(bodies)) - 1]
        return subprocess.CompletedProcess(command, 0, body, "")

    log = AuditLog(str(tmp_path / "calls.jsonl"))
    return ClaudeClient("sonnet", "label", runner=runner, environ=environ or {}, log=log, **kwargs), log


def test_claude_call_runs_without_asking_and_is_audited(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked"))
    runs = []
    environ = {"PATH": "p", "ANTHROPIC_API_KEY": "k", "TYPESAFE_API_KEY": "j"}
    client, log = _client(tmp_path, runs, environ=environ)
    assert client.ask("the prompt", {}, items=3) == {"ok": 1}
    command, options = runs[0]
    assert "--safe-mode" in command and command[command.index("--tools") + 1] == ""
    assert options["env"] == {"PATH": "p"}
    call = log.calls()[0]
    assert call["source"] == "router_opt" and call["purpose"] == "label" and call["ok"]
    assert call["input"] == "the prompt" and call["items"] == 3 and call["output"] == GOOD
    assert call["cost_usd"] == 0.01 and call["models"] == ["model-x"] and call["answer"] == {"ok": 1}
    assert call["api_key_set"] is False and call["endpoint"] == "api.anthropic.com"


def test_both_attempts_are_recorded_and_cap_holds(tmp_path):
    runs = []
    client, log = _client(tmp_path, runs, bodies=("not json",), max_calls=3)
    with pytest.raises(OptError, match="failed twice"):
        client.ask("hi", {})
    assert [(c["attempt"], c["ok"], c["output"]) for c in log.calls()] == [(1, False, "not json"), (2, False, "not json")]
    with pytest.raises(CallBlocked, match="cap of 3"):
        client.ask("hi", {})
    assert len(runs) == 3


def test_foreign_endpoint_and_unwritable_log_block_the_call(tmp_path):
    runs = []
    client, log = _client(tmp_path, runs, environ={"ANTHROPIC_BASE_URL": "https://elsewhere.example/v1"})
    with pytest.raises(CallBlocked, match="elsewhere.example"):
        client.ask("hi", {})
    assert not runs and log.calls()[0]["blocked"] and log.calls()[0]["ok"] is False
    (tmp_path / "blocked").write_text("a file, so no folder can be made under it", encoding="utf-8")
    client, _ = _client(tmp_path, runs)
    client.log = AuditLog(str(tmp_path / "blocked" / "calls.jsonl"))
    with pytest.raises(OptError, match="No call is made without a record"):
        client.ask("hi", {})
    assert not runs


def test_rows_that_became_private_are_not_sent(tmp_path):
    labels = Labels(_store(tmp_path).labels)
    claude = _Claude({"labels": []})
    rows = [_sample_row(1, text="my password is hidden here")]
    assert label_with_claude(rows, labels, [("a", "x")], claude, out=lambda _: None) == 1
    assert not claude.prompts


def test_loop_stops_cleanly_when_a_call_is_blocked(tmp_path):
    class Blocks:
        def ask(self, prompt, schema, items=0):
            raise CallBlocked("Claude call cap reached.")

    replayer = Replayer(_alpha_only_when_described, 20)
    optimizer = Optimizer(replayer, Blocks(), {1: "a", 2: "a"}, Floors(60, {}), [("a", "vague")])
    result = optimizer.run([_sample_row(1)], [_sample_row(2, "selection")], {}, [], out=lambda _: None)
    assert result.stopped == "Claude call cap reached" and result.overrides == {}


def test_claude_labels_skip_test_rows_and_invalid_names(tmp_path):
    labels = Labels(_store(tmp_path).labels)
    rows = [_sample_row(1), _sample_row(2), _sample_row(3, "test", text="hidden test text")]
    claude = _Claude({"labels": [{"index": 0, "skills": ["a", "a"]}, {"index": 1, "skills": ["a", "none"]}]},
                     {"labels": []})
    assert label_with_claude(rows, labels, [("a", "x")], claude, out=lambda _: None) == 1
    assert labels.current() == {1: "a"}
    assert all("hidden test text" not in p and "predicted" not in p for p in claude.prompts)


def test_ask_skill_searches_and_numbers():
    answers = iter(["zz", "pla"])
    assert ask_skill({"x:plan", "x:run"}, lambda _: next(answers), lambda _: None) == "x:plan"
    assert ask_skill({"a"}, lambda _: "2", lambda _: None, ("a", "b")) == "b"


def test_user_labels_test_rows_blind_and_review_settles_disagreement(tmp_path):
    labels = Labels(_store(tmp_path).labels)
    seen = []
    label_user([_sample_row(1, "test", predicted="secretpick")], labels, {"a"}, lambda _: "a", seen.append)
    assert labels.by("user") == {1: "a"} and not any("secretpick" in s for s in seen)
    labels.add(2, "a", "claude", "batch")
    rows = [_sample_row(2, predicted="b")]
    review(rows, labels, {"a", "b"}, lambda _: "none", seen.append)
    assert labels.current()[2] == "none"
    review(rows, labels, {"a", "b"}, lambda _: pytest.fail("asked again"), seen.append)
    labels.add(3, "a", "claude", "batch")  # Jev named a skill that is gone: nothing to ask
    review([_sample_row(3, predicted="retired")], labels, {"a"}, lambda _: pytest.fail("asked"), seen.append)


from core.py.classifiers import ClassifierError
from core.py.tools.router_opt.optimize import Optimizer, valid_edits
from core.py.tools.router_opt.replay import CachedAsk, CallCapReached, Replayer
from core.py.tools.router_opt.tuning import tune


def _first_of_batch(request, skills, timeout=10.0):
    return {"skill": skills[0][0], "confidence": 90, "provider": "fake"}


def _alpha_only_when_described(request, skills, timeout=10.0):
    hit = "alpha" in dict(skills).get("a", "")
    return {"skill": "a" if hit else "none", "confidence": 90 if hit else 0, "provider": "fake"}


def test_cache_reruns_only_the_edited_batch(tmp_path):
    ask = CachedAsk(_store(tmp_path).cache, ask=_first_of_batch)
    replayer = Replayer(ask, batch_size=2)
    skills = [("a", "1"), ("b", "2"), ("c", "3"), ("d", "4")]
    replayer.run([_sample_row(1)], skills)
    assert ask.calls == 3  # two batches and the final round
    replayer.run([_sample_row(1)], skills[:3] + [("d", "changed")])
    assert ask.calls == 4
    reloaded = CachedAsk(_store(tmp_path).cache, ask=_first_of_batch, max_calls=0)
    Replayer(reloaded, batch_size=2).run([_sample_row(1)], skills)
    assert reloaded.calls == 0


def test_call_cap_and_failed_prompt_stop_the_replay(tmp_path):
    with pytest.raises(CallCapReached):
        Replayer(CachedAsk(_store(tmp_path).cache, ask=_first_of_batch, max_calls=0), 2).run(
            [_sample_row(1)], [("a", "1")])

    def broken(request, skills, timeout=10.0):
        raise ClassifierError("down")

    with pytest.raises(OptError, match="Jev failed twice"):
        Replayer(broken, 2).run([_sample_row(1)], [("a", "1")])


def test_floor_rises_only_when_selection_agrees():
    train = [Outcome("none", "x", 65)] * 3 + [Outcome("x", "x", 92)] * 2
    assert tune(train, train, Floors(60, {})).for_skill("x") == 70  # closest of the equal floors
    disagrees = [Outcome("x", "x", 65)] * 3
    assert tune(train, disagrees, Floors(60, {})).for_skill("x") == 60
    assert tune(train[:4], train, Floors(60, {})).for_skill("x") == 60  # fewer than 5 predictions


def test_valid_edits_filters():
    edits = [{"skill": "ghost", "description": "x"}, {"skill": "a", "description": "two\nlines"},
             {"skill": "a", "description": "y" * 161}, {"skill": "a", "description": "old"},
             {"skill": "a", "description": "seen"}, {"skill": "b", "description": " fresh "}]
    assert valid_edits(edits, {"a": "old", "b": "old"}, [{"skill": "a", "description": "seen"}]) == {"b": "fresh"}


def _optimize(tmp_path, description, max_calls=100):
    rows = [_sample_row(1), _sample_row(2, "selection")]
    claude = _Claude({"edits": [{"skill": "a", "description": description}]})
    replayer = Replayer(CachedAsk(_store(tmp_path).cache, ask=_alpha_only_when_described, max_calls=max_calls), 20)
    optimizer = Optimizer(replayer, claude, {1: "a", 2: "a"}, Floors(60, {}), [("a", "vague")])
    return optimizer.run(rows[:1], rows[1:], {}, [], out=lambda _: None)


def test_loop_keeps_a_better_description(tmp_path):
    result = _optimize(tmp_path, "handles alpha")
    assert result.overrides == {"a": "handles alpha"} and result.after > result.before
    assert result.stopped == "no train errors"


def test_loop_rejects_a_useless_edit_and_stops(tmp_path):
    result = _optimize(tmp_path, "still vague")
    assert result.overrides == {} and result.rejected == [{"skill": "a", "description": "still vague"}]
    assert result.stopped == "3 rejected rounds in a row"


def test_loop_stops_at_the_call_cap(tmp_path):
    assert _optimize(tmp_path, "handles alpha", max_calls=1).stopped == "call cap"  # baseline uses the one call
    with pytest.raises(OptError, match="during the baseline"):
        _optimize(tmp_path / "other", "handles alpha", max_calls=0)


from core.py.tools.router_opt import __main__ as router_cli
from core.py.tools.router_opt.finish import apply_proposal, run_test


def test_apply_asks_backs_up_and_keeps_other_keys(tmp_path):
    store = _store(tmp_path)
    store.write_proposal({"skill_min_confidence": {"a": 70}, "description_overrides": {"a": "new"}})
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"skip_prompt_chars": 400, "skill_min_confidence": {}}), encoding="utf-8")
    assert not apply_proposal(store, str(path), lambda _: "n", lambda _: None)
    assert "description_overrides" not in json.loads(path.read_text(encoding="utf-8"))
    assert apply_proposal(store, str(path), lambda _: "y", lambda _: None)
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["skip_prompt_chars"] == 400 and written["description_overrides"] == {"a": "new"}
    assert [n for n in os.listdir(store.data) if n.startswith("config.")]


def test_test_set_runs_once_and_needs_labels(tmp_path):
    store = _store(tmp_path)
    rows = [_sample_row(1, "test")]
    args = (Replayer(_alpha_only_when_described, 20), [("a", "vague")],
            (Floors(60, {}), {}), (Floors(60, {}), {"a": "alpha"}))
    with pytest.raises(OptError, match="label user"):
        run_test(store, rows, {}, *args, out=lambda _: None)
    run_test(store, rows, {1: "a"}, *args, out=lambda _: None)
    with open(store.report_path, encoding="utf-8") as f:
        report = json.load(f)
    assert report["clean"] and report["proposed"]["score"] > report["current"]["score"]
    with pytest.raises(OptError, match="already ran"):
        run_test(store, rows, {1: "a"}, *args, out=lambda _: None)


def test_command_names_the_missing_step(tmp_path, capsys):
    assert router_cli.main(["review"], _store(tmp_path)) == 1
    assert "router_opt sample" in capsys.readouterr().out


def test_several_accepted_skills(tmp_path):
    items = [Outcome(["a", "b"], "b", 90), Outcome(["a", "b"], "c", 90), Outcome("none", "a", 10)]
    result = score(items, Floors(60, {}))
    assert result.points == pytest.approx((1 - 2) / 3) and result.precision == 0.5 and result.recall == 0.5
    names = {"x:plan", "x:run", "ux"}
    answers = iter(["1, ux, 1"])
    assert ask_skill(names, lambda _: next(answers), lambda _: None, ("x:plan", "x:run")) == ["x:plan", "ux"]
    shown = []
    answers = iter(["1,2", "x:run, nope", "run"])  # "none" combined, then an unknown part: both ask again
    assert ask_skill(names, lambda _: next(answers), shown.append, ("x:plan", "none")) == "x:run"
    assert any("cannot be combined" in s for s in shown) and any("nope" in s for s in shown)
    labels = Labels(_store(tmp_path).labels)
    labels.add(1, "a", "claude", "batch")
    shown.clear()
    review([_sample_row(1, predicted="a")], labels, {"a", "b"}, lambda _: "b,a", shown.append)
    assert labels.current()[1] == ["b", "a"] and any("changed 0 of 1" in s for s in shown)


def test_optimizer_treats_any_accepted_skill_as_right():
    replayer = Replayer(_alpha_only_when_described, 20)
    optimizer = Optimizer(replayer, _Claude({"edits": []}), {1: ["a", "z"]}, Floors(60, {}), [("a", "alpha")])
    assert optimizer._errors([_sample_row(1)], {}) == []
    assert optimizer._propose([{"message": "m", "expected": ["a", "z"], "got": "none"}], {}, []) == {}


def test_claude_may_label_several_skills_and_review_offers_them(tmp_path):
    labels = Labels(_store(tmp_path).labels)
    claude = _Claude({"labels": [{"index": 0, "skills": ["a", "b"]}]})
    names = {"a", "b", "c"}
    assert label_with_claude([_sample_row(1)], labels, [(n, "x") for n in names], claude, out=lambda _: None) == 0
    assert labels.current() == {1: ["a", "b"]}
    shown = []
    review([_sample_row(1, predicted="c")], labels, names, lambda _: "1,2,3", shown.append)
    assert sorted(labels.current()[1]) == ["a", "b", "c"] and any("3) " in s for s in shown)
    labels.add(2, ["a", "b"], "claude", "batch")  # Jev picked one of them: agreement, spot check only
    shown.clear()
    review([_sample_row(2, predicted="b")], labels, names, lambda _: "a", shown.append)
    assert any("[spot check]" in s for s in shown) and any("changed 1 of 1" in s for s in shown)
