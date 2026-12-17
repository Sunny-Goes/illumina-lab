"""Experiment identity and naming (D10).

The spec hash IS the experiment's identity: the canonical spec content plus
the pinned illumina SHA and the pinned training-set SHA — the same spec file on a
moved engine or moved ground truth is a *different* experiment. The hash has
12 hex chars; the execution label carries 8 for human browsing (the full hash
rides the ledger and facts rows).

    spec hash   exp identity: <sha12>                   dedupe key, stored everywhere
    label       exp-<sha8>-<name>-<yyyymmdd>-<n>        one execution of the spec
    run_id      <label>-<canary>-<win>-s<k>             one matrix cell's run

Labels and run ids become directory names (the workspace's, illumina's evidence
folder, the LangSmith project) — they stay kebab-safe because canary and win
ids are already kebab (``canaries/models.py``).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Iterable

from illumina_lab.experiment import ExperimentSpec

#: The engine's cap on a supplied run id (illumina ``core/beam/store.py``: one path segment,
#: at most this many characters). Lab run ids embed the label, the canary and the win, so
#: they get long; the lab checks before spawning what the engine would reject at ingest.
MAX_RUN_ID = 128


def too_long(run_ids: Iterable[str]) -> list[str]:
    """Return the run ids the engine would reject for length, each with its size — empty when all fit."""
    return [f"{r} ({len(r)} characters)" for r in run_ids if len(r) > MAX_RUN_ID]


def spec_hash(spec: ExperimentSpec, illumina_sha: str, training_set_sha: str) -> str:
    """Return the experiment's identity: sha256 of {canonical spec, illumina pin, store pin}, 12 hex chars.

    ``canaries`` and ``wins`` are sets to the matrix (expansion sorts them), so they are
    sorted here too: reordering a list in the file is the same experiment, not a new one.
    An unset ``stop_after`` is left out, so a whole-beam spec keeps the hash it had
    before the field existed (D31). The serialized ``azimo`` engine key is frozen:
    renaming it would assign a new identity to every existing experiment.
    """
    content = {**spec.model_dump(), "canaries": sorted(spec.canaries), "wins": sorted(spec.wins)}
    if not spec.stop_after:
        del content["stop_after"]
    blob = json.dumps(
        {"spec": content, "azimo": illumina_sha, "training_set": training_set_sha},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def execution_label(spec: ExperimentSpec, illumina_sha: str, training_set_sha: str, *, now: datetime | None = None, existing: Iterable[str] = ()) -> str:
    """Mint one execution's label: ``exp-<sha8>-<name>-<yyyymmdd>-<n>`` — n is the next free index that day."""
    digest = spec_hash(spec, illumina_sha, training_set_sha)
    now = now or datetime.now(timezone.utc)
    stem = f"exp-{digest[:8]}-{spec.name}-{now:%Y%m%d}"
    taken = set(existing)
    n = 1
    while f"{stem}-{n}" in taken:
        n += 1
    return f"{stem}-{n}"


def run_id(label: str, canary_id: str, win: str, seed: int) -> str:
    """Mint one matrix cell's run id: ``<label>-<canary>-<win>-s<seed>``."""
    return f"{label}-{canary_id}-{win}-s{seed}"
