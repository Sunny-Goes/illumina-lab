"""``illumina-lab run`` — one experiment file, end to end (D5/D10/D16).

The stages already exist; this module is the one place that calls them in order:

    load → identify → preflight → plan → execute → attribute → harvest → summarise

- **identify**: the spec hash is {spec, illumina pin, training-set pin} (D10); the label is
  one execution of it. A rerun mints a new label and runs only the cells the ledger does
  not already hold as finished (D5) — so the summary covers the whole *spec*, across
  labels, never just this execution.
- **preflight** happens before any token is spent and lists every problem at once: the
  spec against both stores, the engine venv, forge (when attributing), and dirty vendor
  checkouts — a dirty tree runs code the recorded pin does not name. A spec the stores
  reject has no plan at all; the environment problems only *block* it, so a dry run
  still prints the plan and names them.
- **attribute before harvest**, so the facts row carries the verdicts (harvest is
  idempotent per run_id and never replays, D4).
- **the tail is resumable**: attribution and harvest cover every execution of the spec,
  not just this one, and run once before planning. An execution that died after its
  beams finished (a replay that raised, Ctrl-C) is completed by the next run instead of
  leaving finished cells that are deduped but never harvested.
- **validity, not judgment** (D16): a run that finished without a single scan, or whose
  scan errored (the engine exits 0 on a dead provider call and reports the hunt as an
  inconclusive finding), never measured the detector. It is marked ``invalid`` in the
  ledger and re-queues on the next run; the exit code is about every cell holding a
  valid run, never about caught or missed.

The engine and the canary store are run inputs (D26): ``--illumina`` / ``--training-set``
take a commit, a branch or a directory, and default to the submodule pins. Both are
resolved once, at the top of :func:`run_experiment`, to a checkout and a SHA; the pair is
then the process's — and every beam's — engine and store for the whole run.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from illumina_lab import facts, identity, naming, score, sources, workspace
from illumina_lab import illumina_interface as illumina
from illumina_lab.canaries.loader import load_canary
from illumina_lab.canaries.models import RegistryError
from illumina_lab.experiment import (
    ExperimentError,
    ExperimentSpec,
    RunSpec,
)
from illumina_lab.judge import attribute, replay
from illumina_lab.orchestrator import ledger
from illumina_lab.orchestrator.matrix import expand, validate_experiment
from illumina_lab.orchestrator.runner import (
    LocalRunner,
    Runner,
    RunResult,
    timeout_from_env,
)
from illumina_lab.validity import STATUSES, invalid_reason, status_of

#: How often the pool looks for a run that ended, seconds.
POLL_S = 0.1



class CellOutcome(BaseModel):
    """One matrix cell's best run under the spec — what the summary prints."""

    model_config = ConfigDict(frozen=True)

    canary: str
    win: str
    seed: int
    status: str = "not-run"  # one of STATUSES
    run_id: str = ""
    findings_by_status: dict[str, int] = {}
    poc_runs: int = 0
    verdicts: list[str] = []
    errored: str = ""


class ExecutionReport(BaseModel):
    """What one ``run`` did: the experiment's identity, the plan, and every cell's outcome."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    name: str
    spec_hash: str
    label: str
    illumina_sha: str = Field(validation_alias=AliasChoices("illumina_sha", "azimo_sha"))
    training_set_sha: str
    dry_run: bool = False
    attributed: bool = True
    planned: list[str] = []  # run ids this execution ran (or would run, on a dry run)
    blockers: list[str] = []  # dry run only: what would stop a real run on this machine
    skipped: int = 0  # cells already finished under this spec
    cells: list[CellOutcome] = []

    @property
    def azimo_sha(self) -> str:
        """Return the engine pin through the pre-rename attribute."""
        return self.illumina_sha

    @property
    def ok(self) -> bool:
        """Return whether every cell of the matrix holds a valid run (D16: validity, never caught/missed)."""
        return bool(self.cells) and all(c.status == "valid" for c in self.cells)


def blockers(engine: sources.Checkout, store: sources.Checkout, *, attribute_runs: bool, allow_dirty: bool, check_engine_venv: bool) -> list[str]:
    """Return every environment reason a run cannot start on this machine — checked before any token is spent.

    A checkout the lab made is clean by construction and gets its venv built by the run,
    so neither rule applies to it; both apply to the operator's own checkouts.
    """
    problems: list[str] = []
    python = sources.engine_python(engine)
    if check_engine_venv and not engine.managed and not python.is_file():
        problems.append(f"the engine venv is missing ({python}) — build it: cd {engine.root} && uv sync")
    if attribute_runs and replay.forge_binary() is None:
        problems.append("forge not found (ILLUMINA_FORGE, PATH, ~/.foundry/bin) — attribution replays PoCs with it; install it or pass --no-attribute")
    if not allow_dirty:
        for name, checkout in (("engine", engine), ("canary store", store)):
            if not checkout.managed and illumina.dirty(checkout.root):
                problems.append(f"the {name} checkout at {checkout.root} has uncommitted changes — its commit would not name what runs; commit them or pass --allow-dirty")
    return problems


def execute(runner: Runner, runs: list[RunSpec], spec: str, *, parallel: int, out: Callable[[str], None]) -> list[RunResult]:
    """Run the cells through any Runner under a concurrency cap, announcing each as it ends.

    Whichever run ends first is reaped first: each run's duration and timeout are its
    own, not those of the run ahead of it in the queue. Results are in completion order.
    """
    results: list[RunResult] = []
    active: list = []

    def reap() -> None:
        while not any(runner.done(h) for h in active):
            time.sleep(POLL_S)
        done = runner.wait(active.pop(next(i for i, h in enumerate(active) if runner.done(h))))
        results.append(done)
        out(f"  {'finished' if done.ok else 'FAILED'}  {done.run_id}  ({done.duration_s:.0f}s)  log: {done.dir}/driver.log")

    for run in runs:
        while len(active) >= max(1, parallel):
            reap()
        out(f"  started   {run.run_id}")
        active.append(runner.submit(run, spec))
    while active:
        reap()
    return results


def complete(digest: str, *, attribute_runs: bool, now: datetime | None = None) -> int:
    """Attribute and harvest every run of this spec not yet harvested; return how many rows were new.

    Covers every execution label the ledger holds for the spec, so the tail of an
    execution that died between its beams and its harvest is finished here. Both
    stages skip what they already did, so calling this twice costs nothing. A newly
    harvested run that finished without hunting is marked ``invalid`` (it re-queues).
    """
    labels = sorted({row["label"] for row in ledger.events() if row["spec"] == digest})
    new = 0
    for label in labels:
        if attribute_runs:
            attribute.attribute_execution(label, now=now)
        for row in facts.harvest_execution(label, now=now):
            new += 1
            if status_of(row) == "invalid" and ledger.state_by_run().get(row.run_id, {}).get("event") == "finished":
                ledger.record_event(
                    "invalid",
                    run_id=row.run_id,
                    label=row.label,
                    spec=digest,
                    cell={"canary": row.canary, "win": row.win, "seed": row.seed},
                    reason=invalid_reason(row),
                )
    return new


def outcomes(spec: ExperimentSpec, digest: str) -> list[CellOutcome]:
    """Return every cell's best harvested run under this spec hash — across all its executions.

    Verdicts come from the attributions log's latest row per PoC, so a re-attribution
    (new fix patches, ``attribute --force``) or an attribution done after a
    ``--no-attribute`` harvest shows here; the facts row's frozen copy is the fallback
    for runs the log does not hold.
    """
    judged: dict[str, list[str]] = {}
    for (run_id, _poc), row in attribute.latest_attributions().items():
        judged.setdefault(run_id, []).append(row.get("verdict", "?"))
    best: dict[tuple[str, str, int], facts.FactsRow] = {}
    for row in facts.read_facts():
        if row.spec != digest:
            continue
        key = (row.canary, row.win, row.seed)
        held = best.get(key)
        if held is None or STATUSES.index(status_of(row)) <= STATUSES.index(status_of(held)):  # ties: the later run
            best[key] = row
    cells = []
    for canary in sorted(spec.canaries):
        for win in sorted(spec.wins):
            for seed in range(1, spec.seeds + 1):
                row = best.get((canary, win, seed))
                if row is None:
                    cells.append(CellOutcome(canary=canary, win=win, seed=seed))
                    continue
                cells.append(
                    CellOutcome(
                        canary=canary,
                        win=win,
                        seed=seed,
                        status=status_of(row),
                        run_id=row.run_id,
                        findings_by_status=row.findings_by_status,
                        poc_runs=len(row.poc_runs),
                        verdicts=judged.get(row.run_id) or [a.get("verdict", "?") for a in row.attributions],
                        errored=row.coverage.errored,
                    )
                )
    return cells


def run_experiment(
    path: Path,
    *,
    parallel: int = 1,
    attribute_runs: bool = True,
    dry_run: bool = False,
    allow_dirty: bool = False,
    illumina: str | None = None,
    training_set: str | None = None,
    azimo: str | None = None,
    runner: Runner | None = None,
    now: datetime | None = None,
    out: Callable[[str], None] = print,
) -> ExecutionReport:
    """Run one experiment file end to end and return the report; ExperimentError when it cannot run.

    ``illumina`` / ``training_set`` name the engine and the canary store: a commit, a branch
    or a directory, the submodule pin when unset (``sources.resolve``). ``azimo`` is the
    engine argument's pre-rename alias. ``runner`` is injectable for tests (a fake driver);
    left unset, the cells run under the engine checkout's own interpreter.
    """
    experiment = identity.from_file(path, illumina=illumina, training_set=training_set, azimo=azimo)  # resolved once
    return run_identified(experiment, parallel=parallel, attribute_runs=attribute_runs, dry_run=dry_run, allow_dirty=allow_dirty, runner=runner, now=now, out=out)


def run_identified(
    experiment: identity.Experiment,
    *,
    parallel: int = 1,
    attribute_runs: bool = True,
    dry_run: bool = False,
    allow_dirty: bool = False,
    runner: Runner | None = None,
    now: datetime | None = None,
    out: Callable[[str], None] = print,
) -> ExecutionReport:
    """Run an experiment whose engine and canary store are already resolved (``identity.from_file``)."""
    if experiment.engine is None:
        raise ExperimentError(f"experiment {experiment.spec.name!r} was identified for reading only — it names no engine checkout to run on")
    with sources.activated(experiment.engine, experiment.store):
        return _run(
            Path(experiment.source), experiment.spec, experiment.engine, experiment.store,
            parallel=parallel, attribute_runs=attribute_runs, dry_run=dry_run, allow_dirty=allow_dirty, runner=runner, now=now, out=out,
        )


def _run(
    path: Path,
    spec: ExperimentSpec,
    engine: sources.Checkout,
    store: sources.Checkout,
    *,
    parallel: int,
    attribute_runs: bool,
    dry_run: bool,
    allow_dirty: bool,
    runner: Runner | None,
    now: datetime | None,
    out: Callable[[str], None],
) -> ExecutionReport:
    """Run the pipeline with the engine and the canary store already chosen and active."""
    illumina_sha, training_set_sha = engine.sha, store.sha
    digest = naming.spec_hash(spec, illumina_sha, training_set_sha)
    attribute_runs = attribute_runs and not spec.stop_after  # a beam that stops early builds no PoC (D31)
    validate_experiment(spec, engine_store=engine.root / "store")  # a spec the stores reject has no plan
    blocked = blockers(engine, store, attribute_runs=attribute_runs, allow_dirty=allow_dirty, check_engine_venv=runner is None)
    if blocked and not dry_run:
        raise ExperimentError(f"experiment {spec.name!r} cannot run:\n- " + "\n- ".join(blocked))

    if not dry_run:  # finish what an earlier execution left behind, before planning: its invalid runs re-queue now
        recovered = complete(digest, attribute_runs=attribute_runs, now=now)
        if recovered:
            out(f"completed {recovered} run(s) an earlier execution finished but never harvested")

    label = naming.execution_label(spec, illumina_sha, training_set_sha, now=now, existing=workspace.execution_labels())
    cells = expand(spec, label, illumina_sha=illumina_sha)
    oversized = naming.too_long(c.run_id for c in cells)
    if oversized:  # the engine rejects these at ingest, after the ledger already says "running" — refuse first
        raise ExperimentError(
            f"experiment {spec.name!r} cannot run: {len(oversized)} run id(s) exceed the engine's {naming.MAX_RUN_ID}-character limit "
            f"(shorten the experiment name, which rides every run id):\n- " + "\n- ".join(oversized)
        )
    todo = ledger.pending(cells, digest)
    report = {
        "name": spec.name,
        "spec_hash": digest,
        "label": label,
        "illumina_sha": illumina_sha,
        "training_set_sha": training_set_sha,
        "dry_run": dry_run,
        "attributed": attribute_runs,
        "planned": [r.run_id for r in todo],
        "skipped": len(cells) - len(todo),
    }
    out(f"experiment {spec.name}  spec {digest}  label {label}")
    out(f"engine: illumina {illumina_sha[:12]} ({engine.source or 'default checkout'})  canary store: training-set {training_set_sha[:12]} ({store.source or 'default checkout'})")
    if spec.stop_after:
        out(f"each beam stops after the {spec.stop_after}: no PoC is built, so nothing is attributed and no bug can count as caught")
    out(f"cells: {len(cells)} in the matrix, {len(cells) - len(todo)} already finished under this spec, {len(todo)} to run")
    if dry_run:
        for run in todo:
            out(f"  would run {run.run_id}")
        if runner is None and engine.managed and not sources.engine_python(engine).is_file():
            out(f"  note: the engine venv for illumina {illumina_sha[:12]} is not built yet — a real run builds it first")
        for problem in blocked:
            out(f"  BLOCKED: {problem}")
        return ExecutionReport(**report, blockers=blocked, cells=outcomes(spec, digest))

    if todo:
        workspace.ensure()
        record = workspace.execution_record_path(label)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "label": label,
                    "spec_hash": digest,
                    "spec": spec.model_dump(),
                    "source": str(path),
                    "illumina_sha": illumina_sha,
                    "illumina_source": engine.source,
                    "training_set_sha": training_set_sha,
                    "training_set_source": store.source,
                    "allow_dirty": allow_dirty,
                    "started_at": (now or datetime.now(timezone.utc)).isoformat(),
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        if runner is None:
            sources.ensure_engine_venv(engine, out)
            runner = LocalRunner(timeout_s=timeout_from_env(), python=sources.engine_python(engine))
        execute(runner, todo, digest, parallel=parallel, out=out)
        if attribute_runs:
            out("attributing PoCs against the canaries' fix patches…")
        complete(digest, attribute_runs=attribute_runs, now=now)
    return ExecutionReport(**report, cells=outcomes(spec, digest))


def _attribution_cell(cell: CellOutcome, attributed: bool, fixes: dict[str, int]) -> str:
    """Render one cell's attribution column — saying so when there was nothing to judge against."""
    if cell.status in ("failed", "not-run"):
        return "-"
    if cell.verdicts:
        return ", ".join(cell.verdicts)
    if not attributed:
        return "not attributed"
    if fixes.get(cell.canary) == 0:
        return "no fix patches for this canary"
    return "no PoCs"


def print_summary(report: ExecutionReport, out: Callable[[str], None] = print) -> None:
    """Print the per-cell table: status, findings, PoC runs, attribution verdicts."""
    fixes: dict[str, int] = {}
    for canary_id in {c.canary for c in report.cells}:
        try:
            fixes[canary_id] = len([b for b in load_canary(canary_id).bugs if b.fix])
        except RegistryError:
            pass
    out("")
    out(f"summary for spec {report.spec_hash} (best run per cell, across executions):")
    for cell in report.cells:
        findings = ", ".join(f"{n} {status}" for status, n in sorted(cell.findings_by_status.items())) or "none"
        note = f"\n           scan errored: {cell.errored}" if cell.errored else ""
        out(f"  {cell.status.upper():8} {cell.canary} × {cell.win} × s{cell.seed}")
        if cell.status != "not-run":
            out(f"           findings: {findings}; PoC runs: {cell.poc_runs}; attribution: {_attribution_cell(cell, report.attributed, fixes)}{note}")
            out(f"           run: {cell.run_id}")
    tally = {s: sum(c.status == s for c in report.cells) for s in STATUSES}
    out(f"{len(report.cells)} cells: " + ", ".join(f"{n} {s}" for s, n in tally.items() if n))
    if not report.ok:
        out("not every cell holds a valid run — rerun the same file to retry the failed and invalid cells")


def main(argv: list[str] | None = None) -> int:
    """Run one experiment file; exit 0 when every cell holds a valid run, 1 otherwise, 2 when it cannot run.

    A dry run exits 0 when a real run could start, 2 when something blocks it.
    """
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("experiment", type=Path, help="the experiment file (JSON: name, canaries, wins, seeds, models, stop_after)")
    p.add_argument("--dry-run", action="store_true", help="print the identity and the plan; run nothing (a named commit is still checked out into the cache)")
    p.add_argument("--parallel", type=int, default=1, help="beams to run at once (default 1)")
    p.add_argument("--no-attribute", action="store_true", help="skip PoC attribution (no forge needed)")
    p.add_argument("--allow-dirty", action="store_true", help="run even when an engine or store checkout has uncommitted changes (recorded)")
    p.add_argument("--illumina", "--azimo", dest="illumina", metavar="COMMIT|BRANCH|DIR", help="the engine to run: a commit or branch of illumina, or a checkout directory (default: the submodule pin; --azimo is a compatibility alias)")
    p.add_argument("--training-set", metavar="COMMIT|BRANCH|DIR", help="the canary store to judge against: a commit, a branch, or a directory (default: the submodule pin)")
    args = p.parse_args(argv)
    try:
        experiment = identity.from_file(args.experiment, illumina=args.illumina, training_set=args.training_set)
        report = run_identified(
            experiment,
            parallel=args.parallel,
            attribute_runs=not args.no_attribute,
            dry_run=args.dry_run,
            allow_dirty=args.allow_dirty,
        )
    except (ExperimentError, RegistryError, RuntimeError, sources.SourceError) as e:
        print(f"illumina-lab run: {e}")
        return 2
    if report.dry_run:
        return 2 if report.blockers else 0
    print_summary(report)
    print(score.headline(score.score_experiment(experiment)) + f"   (details: illumina-lab score {report.spec_hash})")
    return 0 if report.ok else 1


if __name__ == "__main__":
    import sys

    sys.exit(main())
