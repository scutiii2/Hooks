"""Command line for the skill router optimizer.

    python -m core.py.tools.router_opt sample|label claude|label user|review|tune|optimize|test|apply|audit
"""
import argparse
import json
import os
import sys

from hooks.skill_router import catalog as skill_catalog
from hooks.skill_router.picker import SkillPicker

from ... import config, paths
from ...env_load import load_env
from ...training_log import skill_router_log
from .approval import Approver
from .audit import AuditLog, listing
from .claude import ClaudeClient
from .finish import apply_proposal, run_test
from .labeling import Labels, label_user, label_with_claude, review
from .optimize import MAX_EDITS, Optimizer
from .replay import CachedAsk, CallCapReached, Replayer
from .sampling import build_sample
from .scoring import Floors, outcomes, score
from .store import OptError, OptStore
from .tuning import tune

CONFIG_PATH = os.path.join(paths.HOOKS, "skill_router", "config.json")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="router_opt", description="Tune the skill router.")
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="pick prompts from the decision log")
    sample.add_argument("--cwd", default=os.path.dirname(paths.ROOT), help="folder whose skills form the catalog")
    sample.add_argument("--seed", type=int, default=0)
    sample.add_argument("--force", action="store_true")
    label = commands.add_parser("label", help="label the sample")
    label.add_argument("who", choices=("claude", "user"))
    label.add_argument("--model", default="sonnet")
    commands.add_parser("review", help="settle disagreements and spot-check")
    commands.add_parser("tune", help="stage 1: per-skill floors")
    optimize = commands.add_parser("optimize", help="stage 2: descriptions")
    optimize.add_argument("--rounds", type=int, default=8)
    optimize.add_argument("--model", default="sonnet")
    optimize.add_argument("--dry-run", action="store_true")
    test = commands.add_parser("test", help="score the test set once")
    test.add_argument("--again", action="store_true")
    for command in (optimize, test):
        command.add_argument("--max-calls", type=int, default=8000)
        command.add_argument("--fresh", action="store_true", help="ignore cached Jev answers")
    for command in (label, optimize):
        command.add_argument("--max-claude-calls", type=int, default=40)
    commands.add_parser("apply", help="write the proposal to config.json")
    audit = commands.add_parser("audit", help="list the recorded Claude calls")
    audit.add_argument("--show", type=int, metavar="N", help="print call N in full")
    return parser


def _claude(store: OptStore, args, purpose: str) -> ClaudeClient:
    return ClaudeClient(args.model, Approver(), AuditLog(store.claude_calls_path), purpose,
                        max_calls=args.max_claude_calls)


def _floors(per_skill: dict | None = None) -> Floors:
    base = config.get_confidence_threshold("skill_router")
    return Floors(base, config.get_skill_min_confidence() if per_skill is None else per_skill)


def _replayer(store: OptStore, args) -> Replayer:
    load_env("skill_router")
    if not os.environ.get("TYPESAFE_API_KEY", "").strip():
        raise OptError("Set TYPESAFE_API_KEY in .env first.")
    ask = CachedAsk(store.cache, max_calls=args.max_calls, fresh=args.fresh)
    return Replayer(ask, config.get_skill_picker_batch_size())


def _split(rows: list, name: str) -> list:
    return [r for r in rows if r["split"] == name]


def cmd_sample(store: OptStore, args):
    if os.path.exists(store.sample_path) and not args.force:
        raise OptError("A sample exists. Use --force to replace it.")
    previous = os.getcwd()
    os.chdir(args.cwd)
    try:
        skills = SkillPicker(skills=skill_catalog.load_skills("claude")).skills
    finally:
        os.chdir(previous)
    rows = build_sample(skill_router_log.read_all(with_backup=True), {n for n, _ in skills}, _floors(),
                        config.get_skip_prompt_chars(), args.seed)
    if not rows:
        raise OptError("No eligible rows in the decision log.")
    store.write_sample(rows, skills)
    counts = ", ".join(f"{name} {len(_split(rows, name))}" for name in ("train", "selection", "test"))
    print(f"Sampled {counts}. Catalog: {len(skills)} skills. Next: router_opt label claude")


def cmd_label(store: OptStore, args):
    rows, catalog, labels = store.sample(), store.catalog(), Labels(store.labels)
    if args.who == "user":
        label_user(rows, labels, {n for n, _ in catalog})
        return
    left = label_with_claude(rows, labels, catalog, _claude(store, args, "label"))
    print(f"Done, {left} rows left unlabeled. Next: router_opt review")


def cmd_review(store: OptStore, args):
    review(store.sample(), Labels(store.labels), {n for n, _ in store.catalog()})


def cmd_tune(store: OptStore, args):
    rows, labels = store.sample(), Labels(store.labels).current()
    known = {n for n, _ in store.catalog()} | {"none"}
    usable = [r for r in rows if r["predicted"] in known]
    train, selection = (outcomes(_split(usable, name), labels) for name in ("train", "selection"))
    if not train or not selection:
        raise OptError("No labeled train or selection rows. Run: router_opt label claude")
    before = _floors()
    after = tune(train, selection, before)
    old = store.proposal() if os.path.exists(store.proposal_path) else {}
    scores = {"selection_before": score(selection, before).points, "selection_after": score(selection, after).points}
    store.write_proposal({"skill_min_confidence": after.per_skill,
                          "description_overrides": config.get_description_overrides(),
                          "rejected": old.get("rejected", []), "stage1": scores})
    changed = {s: after.for_skill(s) for s in set(before.per_skill) | set(after.per_skill)
               if before.for_skill(s) != after.for_skill(s)}
    print(f"Floors changed: {changed or 'none'}\nSelection score {scores['selection_before']:+.3f} -> "
          f"{scores['selection_after']:+.3f}. Next: router_opt optimize --dry-run")


def cmd_optimize(store: OptStore, args):
    rows, catalog, proposal = store.sample(), store.catalog(), store.proposal()
    labels = Labels(store.labels).current()
    train, selection = ([r for r in _split(rows, name) if r["id"] in labels] for name in ("train", "selection"))
    if not train or not selection:
        raise OptError("No labeled train or selection rows. Run: router_opt label claude")
    if args.dry_run:
        per_prompt = Replayer(None, config.get_skill_picker_batch_size()).calls_per_prompt(len(catalog))
        baseline = per_prompt * (len(train) + len(selection))
        worst = baseline + args.rounds * min(per_prompt, MAX_EDITS + 1) * (len(train) + len(selection))
        print(f"Jev calls, estimate: baseline up to {baseline}, worst case {worst}, cap {args.max_calls}.")
        return
    replayer = _replayer(store, args)
    optimizer = Optimizer(replayer, _claude(store, args, "optimize"), labels,
                          _floors(proposal["skill_min_confidence"]), catalog)

    def keep(overrides, rejected):
        proposal.update(description_overrides=overrides, rejected=rejected)
        store.write_proposal(proposal)

    result = optimizer.run(train, selection, proposal["description_overrides"], proposal["rejected"],
                           args.rounds, on_keep=keep)
    proposal["stage2"] = {"selection_before": result.before, "selection_after": result.after}
    keep(result.overrides, result.rejected)
    print(f"Stopped: {result.stopped}. Selection {result.before:+.3f} -> {result.after:+.3f}. "
          f"Jev calls: {replayer.ask.calls}. Next: router_opt test")


def cmd_test(store: OptStore, args):
    rows, catalog, proposal = store.sample(), store.catalog(), store.proposal()
    run_test(store, rows, Labels(store.labels).by("user"), _replayer(store, args), catalog,
             (_floors(), config.get_description_overrides()),
             (_floors(proposal["skill_min_confidence"]), proposal["description_overrides"]), args.again)


def cmd_apply(store: OptStore, args):
    apply_proposal(store, CONFIG_PATH)


def cmd_audit(store: OptStore, args):
    calls = AuditLog(store.claude_calls_path).calls()
    if args.show is None:
        print(listing(calls))
        return
    if not 0 < args.show <= len(calls):
        raise OptError(f"No call {args.show}; {len(calls)} recorded.")
    call = calls[args.show - 1]
    print(json.dumps({k: v for k, v in call.items() if k != "prompt"}, indent=2, ensure_ascii=False))
    print(f"\n--- prompt ---\n{call['prompt']}")


def main(argv: list[str] | None = None, store: OptStore | None = None) -> int:
    args = _parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # logged prompts can hold characters the console cannot show
    handler = globals()[f"cmd_{args.command}"]
    try:
        handler(store or OptStore(), args)
    except (OptError, CallCapReached) as e:
        print(e)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Saved work stays; run the command again to continue.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
