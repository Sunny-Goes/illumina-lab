"""An experiment, identified: the spec plus the engine and canary-store commits it runs on (D10, D26).

The spec hash is {spec, illumina commit, training-set commit}. Two things need to arrive at
the same hash for the same experiment: ``run``, which makes the runs, and anything that
reads them back (``score``). Both go through here — from the experiment file and the
run inputs, or, for a reader, from a spec hash by way of the execution record ``run``
wrote (``artifacts/<label>/execution.json``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from illumina_lab import naming, sources, workspace
from illumina_lab.experiment import ExperimentError, ExperimentSpec, load_experiment


@dataclass(frozen=True)
class Experiment:
    """One experiment's identity, resolved: what to run (or read) and against which commits."""

    spec: ExperimentSpec
    spec_hash: str
    illumina_sha: str
    store: sources.Checkout  # the canary store at the experiment's training-set commit
    engine: sources.Checkout | None = None  # the engine checkout; None when only reading results back
    source: str = ""  # the experiment file, when it came from one

    @property
    def training_set_sha(self) -> str:
        """Return the training-set commit of the experiment's identity."""
        return self.store.sha

    @property
    def azimo_sha(self) -> str:
        """Return the engine pin through the pre-rename attribute."""
        return self.illumina_sha


def _engine_input(illumina: str | None, azimo: str | None) -> str | None:
    """Resolve the current engine argument and its pre-rename alias."""
    if illumina and azimo and illumina != azimo:
        raise ExperimentError("illumina and azimo name different engines; pass only one engine input")
    return illumina or azimo


def from_file(path: Path, *, illumina: str | None = None, training_set: str | None = None, azimo: str | None = None) -> Experiment:
    """Identify a file on the given engine and store; ``azimo`` is the engine argument's pre-rename alias."""
    spec = load_experiment(path)
    engine = sources.resolve("illumina", _engine_input(illumina, azimo))
    store = sources.resolve("training-set", training_set)
    return Experiment(
        spec=spec,
        spec_hash=naming.spec_hash(spec, engine.sha, store.sha),
        illumina_sha=engine.sha,
        store=store,
        engine=engine,
        source=str(path),
    )


def from_hash(prefix: str) -> Experiment:
    """Identify an experiment already run in this workspace by its spec hash (8+ hex characters).

    Read from the execution records, so it names exactly what was run: the spec as it
    was, and the commits it ran on. The canary store is taken at the recorded commit.
    """
    prefix = prefix.strip().lower()
    found: dict[str, dict] = {}
    for label in workspace.execution_labels():
        record = workspace.read_json(workspace.execution_record_path(label))
        digest = record.get("spec_hash", "")
        if digest and len(prefix) >= 8 and digest.startswith(prefix):
            found[digest] = record
    if not found:
        raise ExperimentError(f"no experiment with spec hash {prefix!r} has been run in {workspace.workspace_root()} (give 8 or more hex characters, or the experiment file)")
    if len(found) > 1:
        raise ExperimentError(f"spec hash {prefix!r} is ambiguous here: {', '.join(sorted(found))}")
    digest, record = next(iter(found.items()))
    recorded = Path(record.get("training_set_source") or "/nonexistent").expanduser()
    if recorded.is_dir() and sources.resolve("training-set", str(recorded)).sha == record["training_set_sha"]:
        store = sources.resolve("training-set", str(recorded))  # the directory it was run from, still at that commit
    else:
        store = sources.at("training-set", record["training_set_sha"])
    return Experiment(spec=ExperimentSpec(**record["spec"]), spec_hash=digest, illumina_sha=record.get("illumina_sha") or record["azimo_sha"], store=store, source=record.get("source", ""))


def named(experiment: str, *, illumina: str | None = None, training_set: str | None = None, azimo: str | None = None) -> Experiment:
    """Identify the experiment a reader's command line names: a file (plus its run inputs) or a spec hash."""
    if Path(experiment).is_file():
        return from_file(Path(experiment), illumina=illumina, training_set=training_set, azimo=azimo)
    if illumina or azimo or training_set:
        raise ExperimentError("--illumina / --training-set go with an experiment file; a spec hash already names both commits")
    return from_hash(experiment)
