"""``illumina-lab health`` — did the engine behave as designed in an experiment (D29).

    illumina-lab health experiments/honk-smoke.json [--illumina … --training-set …]
    illumina-lab health <spec-hash>

The health report of an experiment is the answer of every control on it (``controls/``):
each control judges one stated requirement on the experiment's recorded runs and answers
pass, fail or no data, with the counts behind the answer. Nothing is run and nothing is
replayed; the report reads the facts, so it can be asked for again at any time.

An experiment is named as for ``score``: by its file plus the run inputs it was run with,
or by the spec hash ``run`` printed.

The exit code says whether a report could be produced — 0, or 2 when it could not — and
never depends on what the controls answered (D16).
"""

from __future__ import annotations

import argparse
import json
from typing import Callable

from illumina_lab import controls, facts, identity, sources
from illumina_lab.canaries.models import RegistryError
from illumina_lab.experiment import ExperimentError

#: How an answer is printed; a fail is the one in capitals.
SHOWN = {"pass": "pass", "fail": "FAIL", "no-data": "no data"}


def gather(experiment: identity.Experiment) -> controls.ControlInput:
    """Collect what a control may read for one experiment: its harvested runs, under every label."""
    return controls.ControlInput(spec=experiment.spec, rows=[row for row in facts.read_facts() if row.spec == experiment.spec_hash])


def report(experiment: identity.Experiment, names: list[str] | None = None) -> list[controls.ControlResult]:
    """Answer the named controls (every registered one when unset) for one experiment."""
    data = gather(experiment)
    return [controls.get(name)(data) for name in (names or controls.names())]


def print_report(experiment: identity.Experiment, results: list[controls.ControlResult], out: Callable[[str], None] = print) -> None:
    """Print the report: the experiment, then each control's answer and its per-step counts."""
    out(f"experiment {experiment.spec.name}  spec {experiment.spec_hash}")
    out(f"engine: illumina {experiment.illumina_sha[:12]}  canary store: training-set {experiment.training_set_sha[:12]}")
    for result in results:
        out("")
        out(f"{result.requirement} {result.control}: {SHOWN[result.answer]}   {result.routes} route(s) in {result.valid_runs} valid run(s) of {result.runs}")
        for step in result.steps:
            counts = ", ".join(f"{verdict} {n}" for verdict, n in step.verdicts.items()) or "no route recorded a verdict"
            out(f"  {step.step:16} {SHOWN[step.answer]:8} {counts}")
        if any(step.answer == "no-data" for step in result.steps):
            out(f"  no data: a step with one verdict needs {result.minimum_routes} route(s) or more to fail")
    if not results:
        out("no controls are registered")


def main(argv: list[str] | None = None) -> int:
    """Print one experiment's health report; exit 0 when it was produced, 2 when it could not be."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("experiment", help="the experiment file, or the spec hash `run` printed (8+ hex characters)")
    p.add_argument("--illumina", "--azimo", dest="illumina", metavar="COMMIT|BRANCH|DIR", help="with a file: the engine the experiment was run on (default: the submodule pin; --azimo is a compatibility alias)")
    p.add_argument("--training-set", metavar="COMMIT|BRANCH|DIR", help="with a file: the canary store it was run against (default: the submodule pin)")
    p.add_argument("--control", action="append", metavar="NAME", help=f"answer only this control; repeatable (known: {', '.join(controls.names())})")
    p.add_argument("--json", action="store_true", help="print the report as JSON instead of the readable table")
    args = p.parse_args(argv)
    try:
        experiment = identity.named(args.experiment, illumina=args.illumina, training_set=args.training_set)
        results = report(experiment, args.control)
    except (ExperimentError, RegistryError, RuntimeError, ValueError, sources.SourceError) as e:
        print(f"illumina-lab health: {e}")
        return 2
    if args.json:
        print(json.dumps({"experiment": experiment.spec.name, "spec_hash": experiment.spec_hash, "illumina_sha": experiment.illumina_sha, "controls": [r.model_dump() for r in results]}, indent=1))
    else:
        print_report(experiment, results)
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
