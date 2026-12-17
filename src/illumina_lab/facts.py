"""Harvest: run artifacts become facts rows (D4).

Facts are a *view*, not the truth. The truth is the run's artifacts: the lab's
``artifacts/<label>/<run_id>/`` (state dump, runspec, provenance), illumina's
``illumina-cache/beam/<label>/<run_id>/run.json``, and the ledger. Harvest reads
them and appends one flat row per run to ``facts.jsonl`` — generously: fields
no current metric needs are kept, so a future fitness function never requires
re-running (D4). Rows are flat and join-keyed (``run_id``), DB-mappable (D15).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from illumina_lab import workspace
from illumina_lab.orchestrator import ledger


class CoverageFacts(BaseModel):
    """The detector's provenance, aggregated: what it read, what it cost, whether it errored."""

    model_config = ConfigDict(frozen=True)

    files_read: list[str] = []
    llm_calls: int = 0
    tool_calls: dict[str, int] = {}
    probes: int = 0
    hypotheses: int = 0
    scans: int = 0  # llm_scan entries — 0 means the hunt never happened (the invalid gate)
    errored: str = ""
    errored_category: str = ""  # the engine's code for ``errored`` (illumina #253); "" on engines without codes
    entries: list[dict] = []  # one compact record per detector branch, so a reader can drop a lost branch and keep the rest


class RouteFacts(BaseModel):
    """One route the detector checked, with the verdict each deterministic step recorded on it.

    A copy of the engine's ``route_outcome``, flattened. Every field defaults, and the
    verdict fields default to "not recorded" (``None`` / ``""``), never to a verdict: an
    engine that did not write a field must not read as one that answered.
    """

    model_config = ConfigDict(frozen=True)

    route_id: str = ""
    route_family_id: str = ""
    file: str = ""  # the suspected bug site, as the engine names it (relative to the audit target)
    function: str = ""  # the site's resolved function signature
    lines: tuple[int, int] | None = None  # 1-based inclusive, when the engine recorded a range
    selected_path_id: str = ""
    public_path: list[str] = []
    path_validated: bool | None = None
    grounding_status: str = ""
    repair_attempts: int | None = None
    repair_outcome: str = ""
    emission: str = ""
    unresolved_reasons: list[str] = []
    blocking_reasons: list[str] = []
    evidence_files: list[str] = []
    suppressed: bool | None = None  # None: no suppression decision was attached
    suppression_code: str = ""


class FactsRow(BaseModel):
    """One run's harvested facts — one row per run in facts.jsonl."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    run_id: str
    label: str
    spec: str = ""
    canary: str = ""
    win: str = ""
    seed: int = 0
    illumina_sha: str = Field(default="", validation_alias=AliasChoices("illumina_sha", "azimo_sha"))
    training_set_sha: str = ""
    engine_commit: str = ""  # what the engine itself reported it ran (run.json's code.commit, illumina #226)
    engine_dirty: bool = False
    target_commit: str = ""
    ok: bool = False
    returncode: int = 0
    duration_s: float = 0.0
    findings: list[dict] = []
    findings_by_status: dict[str, int] = {}
    poc_inputs: int = 0
    poc_runs: list[dict] = []
    attributions: list[dict] = []
    coverage: CoverageFacts = CoverageFacts()
    routes: list[RouteFacts] = []
    failures: list[dict] = []  # the engine's contained failures: stage, node, category, message
    error_category: str = ""  # the run's own code; the engine sets it when a bug stopped a branch
    error_category_version: int = 0  # the edition of the engine's code list; 0: the run carries no codes
    run_schema_version: int = 0  # run.json's edition; 0: the file is absent or predates the field
    models: dict[str, str] = {}
    harvested_at: str = ""

    @property
    def azimo_sha(self) -> str:
        """Return the engine pin through the pre-rename attribute."""
        return self.illumina_sha


def harvest_run(label: str, run_id: str, *, now: datetime | None = None) -> FactsRow:
    """Assemble one run's facts row from its artifacts (state dump, runspec, provenance, illumina's run.json, ledger)."""
    run_dir = workspace.run_dir(label, run_id)
    state = workspace.read_json(run_dir / "state.json")
    runspec = workspace.read_json(run_dir / "runspec.json")
    provenance = workspace.read_json(run_dir / "provenance.json")
    run_json = workspace.read_json(workspace.illumina_cache() / "beam" / label / run_id / "run.json")
    latest = ledger.outcome_by_run().get(run_id) or ledger.latest_by_run().get(run_id, {})

    findings = state.get("findings", [])
    by_status: dict[str, int] = {}
    for f in findings:
        by_status[f.get("status", "?")] = by_status.get(f.get("status", "?"), 0) + 1
    harvested = (now or datetime.now(timezone.utc)).isoformat()
    return FactsRow(
        run_id=run_id,
        label=label,
        spec=latest.get("spec", ""),
        canary=runspec.get("canary_id", ""),
        win=runspec.get("win", ""),
        seed=runspec.get("seed", 0),
        illumina_sha=provenance.get("illumina_sha") or provenance.get("azimo_sha") or runspec.get("illumina_sha") or runspec.get("azimo_sha", ""),
        training_set_sha=provenance.get("training_set_sha", ""),
        engine_commit=(run_json.get("code") or {}).get("commit", ""),
        engine_dirty=bool((run_json.get("code") or {}).get("dirty", False)),
        target_commit=(state.get("target") or {}).get("commit", ""),
        ok=(run_dir / "state.json").is_file() and not (run_dir / "error.json").is_file(),
        returncode=latest.get("returncode", 0),
        duration_s=latest.get("duration_s", 0.0),
        findings=findings,
        findings_by_status=by_status,
        poc_inputs=len(state.get("poc_inputs", [])),
        poc_runs=state.get("poc_runs", []),
        attributions=workspace.read_json(workspace.illumina_cache() / "beam" / label / run_id / "attribution.json").get("records", []),
        coverage=_coverage_facts(_coverage_entries(state)),
        routes=_route_facts(state),
        failures=_dicts(run_json.get("failures") if "failures" in run_json else state.get("failures")),
        error_category=run_json.get("error_category") or "",
        error_category_version=_int(run_json.get("error_category_version")) or 0,
        run_schema_version=_int(run_json.get("schema_version")) or 0,
        models=run_json.get("models", {}),
        harvested_at=harvested,
    )


def _coverage_entries(state: dict[str, Any]) -> list[dict]:
    """Return the detector's coverage entries from a state dump, wherever this engine pin put them.

    Since illumina's detector-contract redesign (illumina #194) the entries ride
    ``detector_output.coverage``; earlier pins had a top-level ``coverage`` channel.
    Both shapes are read, so archived runs harvest the same as new ones (D4: facts
    are a re-derivable view over whatever artifacts exist).
    """
    nested = (state.get("detector_output") or {}).get("coverage")
    return list(nested if nested is not None else state.get("coverage") or [])


def _coverage_facts(entries: list[dict]) -> CoverageFacts:
    """Aggregate the coverage entries: llm_scan entries plus probe entries (illumina #155).

    The typed contract dumps unset fields as explicit nulls, so every read tolerates ``None``.
    """
    scans = [c for c in entries if c.get("kind") == "llm_scan"]
    probes = [c for c in entries if c.get("kind") == "probe"]
    tool_calls: dict[str, int] = {}
    for c in scans:
        for tool, n in (c.get("tool_calls") or {}).items():
            tool_calls[tool] = tool_calls.get(tool, 0) + n
    return CoverageFacts(
        files_read=sorted({f for c in scans for f in c.get("files_read") or []}),
        llm_calls=sum(c.get("llm_calls") or 0 for c in scans),
        tool_calls=tool_calls,
        probes=len(probes),
        hypotheses=sum(p.get("hypotheses") or 0 for p in probes),
        scans=len(scans),
        errored=next((c["errored"] for c in scans if c.get("errored")), ""),
        errored_category=next((c.get("errored_category") or "" for c in scans if c.get("errored")), ""),
        entries=[{k: c.get(k) for k in _ENTRY_KEYS} for c in entries],
    )


_ENTRY_KEYS = ("kind", "detector", "invariant", "llm_calls", "candidates_proposed", "hypotheses", "errored", "errored_category", "second_exploration_errored", "skipped")


def _route_facts(state: dict[str, Any]) -> list[RouteFacts]:
    """Copy the detector's route outcomes out of a state dump; empty when the engine recorded none.

    Harvest reads and never judges (D4, D28): a route's verdicts are copied as the
    engine wrote them, a missing one stays "not recorded", and whether a route is
    right, or lands on a known bug, is for a reader of the facts to say.
    """
    return [_route(r) for r in _dicts((state.get("detector_output") or {}).get("routes"))]


def _route(route: dict[str, Any]) -> RouteFacts:
    site = route.get("bug_site") if isinstance(route.get("bug_site"), dict) else {}
    span = site.get("source_range") if isinstance(site.get("source_range"), dict) else {}
    start, end = _int(span.get("start_line")), _int(span.get("end_line"))
    suppression = route.get("suppression") if isinstance(route.get("suppression"), dict) else None
    validated, suppressed = route.get("path_validated"), (suppression or {}).get("suppressed")
    return RouteFacts(
        route_id=_str(route.get("route_id")),
        route_family_id=_str(route.get("route_family_id")),
        file=_str(site.get("file")),
        function=_str(site.get("function_signature")),
        lines=(start, end) if start is not None and end is not None else None,
        selected_path_id=_str(route.get("selected_path_id")),
        public_path=_strs(route.get("public_path")),
        path_validated=validated if isinstance(validated, bool) else None,
        grounding_status=_str(route.get("grounding_status")),
        repair_attempts=_int(route.get("repair_attempts")),
        repair_outcome=_str(route.get("repair_outcome")),
        emission=_str(route.get("emission")),
        unresolved_reasons=_strs(route.get("unresolved_reasons")),
        blocking_reasons=_strs(route.get("blocking_reasons")),
        evidence_files=_strs(route.get("evidence_files")),
        suppressed=suppressed if isinstance(suppressed, bool) else None,
        suppression_code=_str((suppression or {}).get("code")),
    )


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _strs(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _dicts(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def read_facts() -> list[FactsRow]:
    """Read every facts row, in append order; empty when no facts log exists yet."""
    path = workspace.facts_path()
    if not path.is_file():
        return []
    return [FactsRow(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def harvest_execution(label: str, *, now: datetime | None = None) -> list[FactsRow]:
    """Harvest every run of one execution into facts.jsonl — idempotent per run_id. Returns the new rows."""
    root = workspace.artifacts_dir(label)
    if not root.is_dir():
        return []
    known = {row.run_id for row in read_facts()}
    new = [harvest_run(label, d.name, now=now) for d in sorted(root.iterdir()) if d.is_dir() and d.name not in known]
    if new:
        path = workspace.facts_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            for row in new:
                f.write(row.model_dump_json() + "\n")
    return new


def rebuild(*, now: datetime | None = None) -> tuple[int, int]:
    """Re-derive facts.jsonl from the artifacts; return (rows re-harvested, rows kept as they were).

    Harvest is idempotent per run, so a row written before harvest learned a field
    never gains it. Facts are a view (D4), so the remedy is to derive the view again:
    every run whose artifact directory still exists is harvested afresh, including
    runs no row covered yet, and a row whose artifacts are gone is kept untouched.
    The file is replaced in one step, so a reader never sees half of it.
    """
    fresh: dict[str, FactsRow] = {}
    for label in workspace.execution_labels():
        for d in sorted(workspace.artifacts_dir(label).iterdir()):
            if d.is_dir():
                fresh[d.name] = harvest_run(label, d.name, now=now)
    rows, kept = [], 0
    for old in read_facts():
        if old.run_id in fresh:
            rows.append(fresh.pop(old.run_id))
        else:
            rows.append(old)
            kept += 1
    rows.extend(fresh.values())
    path = workspace.facts_path()
    if rows:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(row.model_dump_json() + "\n" for row in rows), encoding="utf-8")
        os.replace(tmp, path)
    return len(rows) - kept, kept


def main(argv: list[str] | None = None) -> int:
    """Run ``illumina-lab harvest``: re-derive the facts from the recorded artifacts."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="illumina-lab harvest",
        description="Re-derive facts.jsonl from the run artifacts already in the workspace. Runs nothing and judges nothing: "
        "use it after harvest learns a new field, so that rows written earlier gain it.",
    )
    parser.parse_args(argv)
    harvested, kept = rebuild()
    print(f"facts: {harvested} row(s) re-derived from artifacts, {kept} kept (artifacts no longer present) → {workspace.facts_path()}")
    return 0
