"""``illumina-lab compare`` — two experiments side by side: cells, score and health (D30).

    illumina-lab compare <baseline> <candidate>
    illumina-lab compare experiments/honk-smoke.json --baseline <commit> --candidate <commit>

The first form takes two experiments already run, each named by the spec hash ``run``
printed (or by a file, read on the default engine). The second names one experiment file
on two engine commits, which is the question a fix asks: the same experiment before and
after, differing only in the engine.

Nothing is run and nothing new is computed: the score is the fitness function's and the
health is the controls', each applied to both sides. Both are computed over the **common
cells** only — the canary × win pairs that hold a valid run on both sides — so that a
cell lost to a provider failure on one side cannot pass for a change in the engine. Cells
left out are listed. Seeds are repetitions and are counted, not paired.

The comparison reports what moved and never says which side is better: with few seeds a
bug moving from missed to caught can be noise, and the lab has no repeated-run statistics.
Whatever differs between the two identities is named, and nothing is refused for it.

The exit code says whether a comparison could be produced — 0, or 2 when it could not.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from illumina_lab import controls, fitness, health, identity, score, sources
from illumina_lab.canaries.models import RegistryError
from illumina_lab.experiment import ExperimentError
from illumina_lab.facts import FactsRow
from illumina_lab.validity import STATUSES, status_of

Cell = tuple[str, str]  # canary × win; seeds are repetitions inside it


class Side(BaseModel):
    """One of the two experiments, as the comparison identifies it."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    name: str
    spec_hash: str
    illumina_sha: str = Field(validation_alias=AliasChoices("illumina_sha", "azimo_sha"))
    training_set_sha: str
    runs: int = 0  # harvested runs of the experiment
    valid_runs: int = 0
    run_schema_versions: list[int] = []  # the editions of run.json its valid runs recorded
    error_category_versions: list[int] = []  # the editions of the engine's failure codes they recorded

    @property
    def azimo_sha(self) -> str:
        """Return the engine pin through the pre-rename attribute."""
        return self.illumina_sha


class CellPair(BaseModel):
    """One canary × win on both sides: the best status each holds, and the seeds that were valid."""

    model_config = ConfigDict(frozen=True)

    canary: str
    win: str
    baseline: str  # one of validity.STATUSES, or "not-in-spec"
    candidate: str
    baseline_valid_seeds: int = 0
    candidate_valid_seeds: int = 0
    common: bool = False  # valid on both sides: the comparison reads it


class BugChange(BaseModel):
    """A ground-truth bug whose status differs between the two sides."""

    model_config = ConfigDict(frozen=True)

    canary: str
    bug: str
    baseline: str  # a fitness.BUG_STATUSES value, or "absent" when that side's store does not list the bug
    candidate: str


class ScorePair(BaseModel):
    """One fitness function on both sides, over the common cells."""

    model_config = ConfigDict(frozen=True)

    fitness: str
    baseline: fitness.Score
    candidate: fitness.Score
    changes: list[BugChange] = []


class ControlPair(BaseModel):
    """One control on both sides, over the common cells."""

    model_config = ConfigDict(frozen=True)

    control: str
    requirement: str
    baseline: controls.ControlResult
    candidate: controls.ControlResult


class Comparison(BaseModel):
    """Two experiments side by side."""

    model_config = ConfigDict(frozen=True)

    baseline: Side
    candidate: Side
    differs: list[str] = []  # what differs between the two identities; empty: the same experiment
    warnings: list[str] = []
    cells: list[CellPair] = []
    score: ScorePair
    health: list[ControlPair] = []


def compare(baseline: identity.Experiment, candidate: identity.Experiment, *, fitness_name: str = score.DEFAULT_FITNESS) -> Comparison:
    """Compare two experiments from what is recorded: cells, then score and health over the common cells."""
    inputs = (score.gather(baseline), score.gather(candidate))
    cells = _cells(baseline, candidate, inputs[0].rows, inputs[1].rows)
    common = {(c.canary, c.win) for c in cells if c.common}
    scores, results = [], []
    for data in inputs:
        kept = [row for row in data.rows if (row.canary, row.win) in common]
        scores.append(fitness.get(fitness_name)(data.model_copy(update={"rows": kept})))
        control_input = controls.ControlInput(spec=data.spec, rows=kept)
        results.append([controls.get(name)(control_input) for name in controls.names()])
    sides = (_side(baseline, inputs[0].rows), _side(candidate, inputs[1].rows))
    return Comparison(
        baseline=sides[0],
        candidate=sides[1],
        differs=_differs(baseline, candidate),
        warnings=_warnings(*sides),
        cells=cells,
        score=ScorePair(fitness=fitness_name, baseline=scores[0], candidate=scores[1], changes=_bug_changes(scores[0], scores[1])),
        health=[ControlPair(control=a.control, requirement=a.requirement, baseline=a, candidate=b) for a, b in zip(results[0], results[1], strict=True)],
    )


def _side(experiment: identity.Experiment, rows: list[FactsRow]) -> Side:
    valid = [row for row in rows if status_of(row) == "valid"]
    return Side(
        name=experiment.spec.name,
        spec_hash=experiment.spec_hash,
        illumina_sha=experiment.illumina_sha,
        training_set_sha=experiment.training_set_sha,
        runs=len(rows),
        valid_runs=len(valid),
        run_schema_versions=sorted({row.run_schema_version for row in valid}),
        error_category_versions=sorted({row.error_category_version for row in valid}),
    )


def _differs(a: identity.Experiment, b: identity.Experiment) -> list[str]:
    out = []
    if a.illumina_sha != b.illumina_sha:
        out.append("engine commit")
    if a.training_set_sha != b.training_set_sha:
        out.append("canary store commit")
    left, right = a.spec.model_dump(), b.spec.model_dump()
    out.extend(f"the experiment's {key}" for key in left if left[key] != right.get(key))
    return out


def _warnings(a: Side, b: Side) -> list[str]:
    out = []
    if a.spec_hash == b.spec_hash:
        out.append("both sides are the same experiment: every difference below is zero by construction")
    if a.valid_runs and b.valid_runs:
        for what, left, right in (
            ("run.json edition", a.run_schema_versions, b.run_schema_versions),
            ("failure-code edition", a.error_category_versions, b.error_category_versions),
        ):
            if left != right:
                out.append(f"the two sides recorded different {what}s ({_list(left)} against {_list(right)}): the engine changed what a run records between them, so the same field may not mean the same thing")
    return out


def _list(values: list[int]) -> str:
    return ", ".join(map(str, values)) or "none"


def _cells(a: identity.Experiment, b: identity.Experiment, rows_a: list[FactsRow], rows_b: list[FactsRow]) -> list[CellPair]:
    def per_side(experiment: identity.Experiment, rows: list[FactsRow]) -> tuple[dict[Cell, str], dict[Cell, set[int]]]:
        matrix = {(c, w) for c in experiment.spec.canaries for w in experiment.spec.wins}
        best: dict[Cell, str] = {cell: "not-run" for cell in matrix}
        seeds: dict[Cell, set[int]] = {}
        for row in rows:
            cell, status = (row.canary, row.win), status_of(row)
            if cell in matrix and STATUSES.index(status) < STATUSES.index(best[cell]):
                best[cell] = status
            if cell in matrix and status == "valid":
                seeds.setdefault(cell, set()).add(row.seed)
        return best, seeds

    (best_a, seeds_a), (best_b, seeds_b) = per_side(a, rows_a), per_side(b, rows_b)
    return [
        CellPair(
            canary=cell[0],
            win=cell[1],
            baseline=best_a.get(cell, "not-in-spec"),
            candidate=best_b.get(cell, "not-in-spec"),
            baseline_valid_seeds=len(seeds_a.get(cell, ())),
            candidate_valid_seeds=len(seeds_b.get(cell, ())),
            common=best_a.get(cell) == "valid" and best_b.get(cell) == "valid",
        )
        for cell in sorted(set(best_a) | set(best_b))
    ]


def _bug_changes(a: fitness.Score, b: fitness.Score) -> list[BugChange]:
    left = {(o.canary, o.bug): o.status for o in a.bugs}
    right = {(o.canary, o.bug): o.status for o in b.bugs}
    return [
        BugChange(canary=key[0], bug=key[1], baseline=left.get(key, "absent"), candidate=right.get(key, "absent"))
        for key in sorted(set(left) | set(right))
        if left.get(key) != right.get(key)
    ]


def _value(s: fitness.Score) -> str:
    return f"{s.numerator}/{s.denominator} ({s.value:.1%})" if s.value is not None else "nothing to divide by"


def _counts(step: controls.StepResult) -> str:
    return ", ".join(f"{verdict} {n}" for verdict, n in step.verdicts.items()) or "no verdict recorded"


def print_comparison(c: Comparison, out: Callable[[str], None] = print) -> None:
    """Print the comparison: identities, what differs, cells, then score and health over the common cells."""
    for label, side in (("baseline ", c.baseline), ("candidate", c.candidate)):
        out(f"{label}  {side.name}  spec {side.spec_hash}  illumina {side.illumina_sha[:12]}  training-set {side.training_set_sha[:12]}  {side.valid_runs} valid run(s) of {side.runs}")
    out(f"differs in: {', '.join(c.differs) or 'nothing'}")
    for warning in c.warnings:
        out(f"warning: {warning}")

    common = [cell for cell in c.cells if cell.common]
    left_out = [cell for cell in c.cells if not cell.common]
    out("")
    out(f"cells: {len(common)} valid on both sides, {len(left_out)} left out")
    for cell in common:
        out(f"  compared  {cell.canary} × {cell.win}   valid seeds {cell.baseline_valid_seeds} and {cell.candidate_valid_seeds}")
    for cell in left_out:
        out(f"  left out  {cell.canary} × {cell.win}   baseline {cell.baseline.replace('-', ' ')}, candidate {cell.candidate.replace('-', ' ')}")
    scope = f"over the {len(common)} common cell(s)"
    if not common:
        out("")
        out("no cell is valid on both sides, so there is nothing to compare: the score and the health below are empty")

    out("")
    out(f"{c.score.fitness}: {_value(c.score.baseline)}  →  {_value(c.score.candidate)}   {scope}")
    for change in c.score.changes:
        out(f"  {change.baseline.replace('-', ' ')} → {change.candidate.replace('-', ' ')}   {change.canary} / {change.bug}")
    if not c.score.changes:
        out("  no bug changed status")

    for pair in c.health:
        out("")
        moved = health.SHOWN[pair.baseline.answer] if pair.baseline.answer == pair.candidate.answer else f"{health.SHOWN[pair.baseline.answer]} → {health.SHOWN[pair.candidate.answer]}"
        out(f"{pair.requirement} {pair.control}: {moved}   {pair.baseline.routes} and {pair.candidate.routes} route(s), {scope}")
        width = max((len(_counts(step)) for step in pair.baseline.steps), default=0)
        for a, b in zip(pair.baseline.steps, pair.candidate.steps, strict=True):
            mark = "  " if a.answer == b.answer else "≠ "
            out(f"  {mark}{a.step:16} {health.SHOWN[a.answer]:8} {_counts(a):{width}}   →   {health.SHOWN[b.answer]:8} {_counts(b)}")
    out("")
    out("this reports what moved, not which side is better: with few seeds a change can be noise")


def _experiments(args: argparse.Namespace) -> tuple[identity.Experiment, identity.Experiment]:
    if len(args.experiment) == 2:
        if args.baseline or args.candidate or args.training_set:
            raise ExperimentError("--baseline / --candidate / --training-set go with one experiment file; two experiments are each named by a spec hash or a file")
        return identity.named(args.experiment[0]), identity.named(args.experiment[1])
    if len(args.experiment) != 1:
        raise ExperimentError("name two experiments, or one experiment file with --baseline and --candidate")
    path = Path(args.experiment[0])
    if not path.is_file():
        raise ExperimentError(f"{path} is not an experiment file: one argument must be a file, compared on two engine commits with --baseline and --candidate")
    if not (args.baseline and args.candidate):
        raise ExperimentError("one experiment file needs both --baseline and --candidate, the two engine commits to compare it on")
    return tuple(identity.from_file(path, illumina=commit, training_set=args.training_set) for commit in (args.baseline, args.candidate))  # type: ignore[return-value]


def main(argv: list[str] | None = None) -> int:
    """Print the comparison of two experiments; exit 0 when it was produced, 2 when it could not be."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("experiment", nargs="+", help="two experiments (spec hashes `run` printed, or files), baseline first; or one experiment file with --baseline and --candidate")
    p.add_argument("--baseline", metavar="COMMIT|BRANCH|DIR", help="with one file: the engine of the baseline side")
    p.add_argument("--candidate", metavar="COMMIT|BRANCH|DIR", help="with one file: the engine of the candidate side")
    p.add_argument("--training-set", metavar="COMMIT|BRANCH|DIR", help="with one file: the canary store both sides were run against (default: the submodule pin)")
    p.add_argument("--fitness", default=score.DEFAULT_FITNESS, help=f"the fitness function (default {score.DEFAULT_FITNESS}; known: {', '.join(fitness.names())})")
    p.add_argument("--json", action="store_true", help="print the comparison as JSON instead of the readable table")
    args = p.parse_args(argv)
    try:
        baseline, candidate = _experiments(args)
        comparison = compare(baseline, candidate, fitness_name=args.fitness)
    except (ExperimentError, RegistryError, RuntimeError, ValueError, sources.SourceError) as e:
        print(f"illumina-lab compare: {e}")
        return 2
    if args.json:
        print(comparison.model_dump_json(indent=1))
    else:
        print_comparison(comparison)
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
