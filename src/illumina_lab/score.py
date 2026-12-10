"""``illumina-lab score`` — one number for an experiment, from what is already on disk (D27).

    illumina-lab score experiments/honk-smoke.json [--azimo … --training-set …]
    illumina-lab score <spec-hash>

Gathers the experiment's harvested runs (facts), the current attribution verdicts
(the attributions log, latest per PoC) and its canaries' bug lists — taken from the canary
store at the experiment's own training-set commit — and hands them to a fitness function
(``fitness/``). No beam runs and nothing is replayed, so the score can be asked for again
at any time, and after a re-attribution it follows the new verdicts.

An experiment is named by its file plus the same run inputs ``run`` takes (the identity
is the file's content and both commits), or by the spec hash ``run`` printed.

The exit code says whether a score could be produced — 0, or 2 when it could not — and
never depends on the value (D16).
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

from illumina_lab import facts, fitness, identity, sources
from illumina_lab.canaries.loader import load_canary
from illumina_lab.canaries.models import RegistryError
from illumina_lab.experiment import ExperimentError
from illumina_lab.judge import attribute

DEFAULT_FITNESS = "strict-recall"


def gather(experiment: identity.Experiment) -> fitness.ScoreInput:
    """Collect what a fitness function may read for one experiment: rows, verdicts, judged runs, bugs."""
    rows = [row for row in facts.read_facts() if row.spec == experiment.spec_hash]
    mine = {row.run_id for row in rows}
    verdicts: dict[str, list[dict]] = {}
    for (run_id, _poc), record in attribute.latest_attributions().items():
        if run_id in mine:
            verdicts.setdefault(run_id, []).append(record)
    bugs = {canary_id: list(load_canary(canary_id, experiment.store.root).bugs) for canary_id in experiment.spec.canaries}
    return fitness.ScoreInput(spec=experiment.spec, rows=rows, verdicts=verdicts, judged=frozenset(attribute.attributed_run_ids() & mine), bugs=bugs)


def score_experiment(experiment: identity.Experiment, name: str = DEFAULT_FITNESS) -> fitness.Score:
    """Score one experiment with a registered fitness function."""
    return fitness.get(name)(gather(experiment))


def headline(score: fitness.Score) -> str:
    """Render the one-line result: the fraction, the cell tally, and whether the experiment is complete."""
    value = f"{score.numerator}/{score.denominator} ({score.value:.1%})" if score.value is not None else "no measured, scoreable bug — nothing to divide by"
    tally = ", ".join(f"{n} {status}" for status, n in score.cells.items() if n) or "no cells"
    return f"{score.fitness}: {value}   cells: {tally}" + ("" if score.complete else "   INCOMPLETE")


def print_score(experiment: identity.Experiment, score: fitness.Score, out: Callable[[str], None] = print) -> None:
    """Print the score: the headline, then every bug by canary, then what keeps it incomplete."""
    out(f"experiment {experiment.spec.name}  spec {experiment.spec_hash}")
    out(f"engine: azimo {experiment.azimo_sha[:12]}  canary store: training-set {experiment.training_set_sha[:12]}")
    out(headline(score))
    for canary in sorted({b.canary for b in score.bugs}):
        out("")
        out(canary)
        rows = [b for b in score.bugs if b.canary == canary]
        for status in ("caught", "missed", "not-measured"):
            for b in (b for b in rows if b.status == status):
                seeds = f"   {len(b.seeds_caught)} of {len(b.seeds_measured)} seed(s)" if status == "caught" else ""
                reason = f"   ({b.reason})" if b.reason else ""
                out(f"  {status.replace('-', ' '):13} {b.bug}{seeds}{reason}")
        unscoreable = [b for b in rows if b.status == "not-scoreable"]
        if unscoreable:
            out(f"  {'not scoreable':13} {len(unscoreable)} bug(s) without a fix patch: {', '.join(b.bug for b in unscoreable[:6])}{', …' if len(unscoreable) > 6 else ''}")
    if score.unjudged_runs:
        out("")
        out(f"{len(score.unjudged_runs)} valid run(s) were never attributed, so their cells do not count yet — illumina-lab attribute --label <label>")
    if not score.complete:
        out("incomplete: not every cell of the matrix holds a valid, attributed run — rerun the experiment to fill them")


def main(argv: list[str] | None = None) -> int:
    """Score one experiment; exit 0 when a score was produced, 2 when it could not be."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("experiment", help="the experiment file, or the spec hash `run` printed (8+ hex characters)")
    p.add_argument("--azimo", metavar="COMMIT|BRANCH|DIR", help="with a file: the engine the experiment was run on (default: the submodule pin)")
    p.add_argument("--training-set", metavar="COMMIT|BRANCH|DIR", help="with a file: the canary store it was run against (default: the submodule pin)")
    p.add_argument("--fitness", default=DEFAULT_FITNESS, help=f"the fitness function (default {DEFAULT_FITNESS}; known: {', '.join(fitness.names())})")
    p.add_argument("--json", action="store_true", help="print the score as JSON instead of the readable table")
    args = p.parse_args(argv)
    try:
        if Path(args.experiment).is_file():
            experiment = identity.from_file(Path(args.experiment), azimo=args.azimo, training_set=args.training_set)
        elif args.azimo or args.training_set:
            raise ExperimentError("--azimo / --training-set go with an experiment file; a spec hash already names both commits")
        else:
            experiment = identity.from_hash(args.experiment)
        score = score_experiment(experiment, args.fitness)
    except (ExperimentError, RegistryError, RuntimeError, ValueError, sources.SourceError) as e:
        print(f"illumina-lab score: {e}")
        return 2
    if args.json:
        print(score.model_dump_json(indent=1))
    else:
        print_score(experiment, score)
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
