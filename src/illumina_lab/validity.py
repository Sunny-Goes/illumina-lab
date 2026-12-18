"""Run validity (D16, D25): did a run measure the detector at all?

Not a judgment about what was caught: a run is *valid* when the engine ran to a state
dump and its hunt actually happened. Everything that reads facts to count or score
(the ``run`` summary, the fitness functions) filters on this first, so a run that never
reached a model can neither pass as a clean miss nor be protected by dedupe.
"""

from __future__ import annotations

from illumina_lab import facts

#: A cell's status, best first — a summary shows the best run a cell has under the spec.
STATUSES = ("valid", "invalid", "failed", "not-run")


def invalid_reason(row: facts.FactsRow) -> str:
    """Return why a finished run measured nothing, or "" when it is valid.

    The engine exits 0 even when the hunt died — a missing provider key, a dropped
    connection — and still writes a scan record, so "a scan exists" is not enough: the
    scan must not have errored.
    """
    if row.engine_commit and row.illumina_sha and row.engine_commit != row.illumina_sha:
        return f"the engine reports it ran commit {row.engine_commit[:12]}, not the {row.illumina_sha[:12]} this run was pinned to"
    if row.coverage.scans == 0:
        return "no llm_scan coverage record — the hunt never happened"
    if row.coverage.errored:
        return f"the scan errored — {row.coverage.errored}"
    return ""


def status_of(row: facts.FactsRow) -> str:
    """Classify one harvested run: ``failed`` (no state dump), ``invalid`` (never hunted, or the hunt errored), else ``valid``."""
    if not row.ok:
        return "failed"
    return "invalid" if invalid_reason(row) else "valid"
