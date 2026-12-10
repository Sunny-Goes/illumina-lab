"""The workspace seam — the one module that knows where the lab persists (D15).

Everything the lab writes — the run ledger, the facts log, per-run artifacts,
azimo's run caches — lives under one workspace root and is located through
this module, never through ad-hoc paths elsewhere. Local files today: the
ledger and facts records are flat and join-keyed (``run_id`` joins
everything), mapping 1:1 onto tables when a DB backend arrives — swapping
backends means this module, never the pipeline.

Layout:

    <workspace>/
    ├── ledger.jsonl                    # one row per run event (submitted/running/finished/failed/invalid/attributed)
    ├── facts.jsonl                     # one row per harvested run
    ├── attributions.jsonl              # one row per judged PoC (latest-wins per (run_id, poc))
    ├── checkouts/<repo>/<sha>/           # engine / canary-store commits named as run inputs (a cache)
    ├── artifacts/<label>/execution.json  # what one execution was asked to run (spec, hash, pins)
    ├── artifacts/<label>/<run_id>/     # what the lab wrote about a run (spec, state dump, logs)
    └── illumina-cache/beam/<label>/    # the driver's ILLUMINA_CACHE — azimo's evidence tree
                                        #   (its RUN_LABEL nests per-execution under it)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ENV_VAR = "ILAB_WORKSPACE"


def workspace_root() -> Path:
    """Return the workspace root: ``$ILAB_WORKSPACE`` when set, else ``<repo>/runs/``."""
    raw = os.environ.get(ENV_VAR, "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parents[2] / "runs"


def ledger_path() -> Path:
    """Return the run ledger's path (append-only JSONL)."""
    return workspace_root() / "ledger.jsonl"


def facts_path() -> Path:
    """Return the facts log's path (append-only JSONL)."""
    return workspace_root() / "facts.jsonl"


def attributions_path() -> Path:
    """Return the attributions log's path (append-only JSONL, latest-wins per ``(run_id, poc)``)."""
    return workspace_root() / "attributions.jsonl"


def artifacts_dir(label: str) -> Path:
    """Return the artifacts dir of one execution of an experiment."""
    return workspace_root() / "artifacts" / label


def checkout_dir(repo: str, sha: str) -> Path:
    """Return where one commit of an input repo (``azimo``, ``training-set``) is checked out — a cache, safe to delete."""
    return workspace_root() / "checkouts" / repo / sha


def execution_record_path(label: str) -> Path:
    """Return one execution's record: the spec it ran, its hash, and the pins (the hash alone cannot be traced back)."""
    return artifacts_dir(label) / "execution.json"


def run_dir(label: str, run_id: str) -> Path:
    """Return one run's artifact dir within an execution."""
    return artifacts_dir(label) / run_id


def illumina_cache() -> Path:
    """Return the ``ILLUMINA_CACHE`` the driver sets — azimo's ``ILLUMINA_RUN_LABEL`` nests per-execution evidence under it."""
    return workspace_root() / "illumina-cache"


def ensure() -> Path:
    """Create the workspace layout if missing; return the root."""
    root = workspace_root()
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    return root


def execution_labels() -> list[str]:
    """Return the existing execution labels (artifact dir names) — the label minter's taken-set."""
    root = workspace_root() / "artifacts"
    return sorted(d.name for d in root.iterdir() if d.is_dir()) if root.is_dir() else []


def read_json(path: Path) -> dict[str, Any]:
    """Read one JSON artifact; absent or malformed reads as empty — readers of run artifacts never die on a partial run."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
