"""Harvest tests — fabricated run artifacts become facts rows. Offline."""

import json
from pathlib import Path

import pytest

from illumina_lab import workspace
from illumina_lab.experiment import RunSpec
from illumina_lab.facts import harvest_execution, harvest_run, read_facts
from illumina_lab.orchestrator import ledger

LABEL = "exp-x-smoke-20261103-1"
RUN_ID = f"{LABEL}-cb-snap-griefing-s1"

STATE = {
    "run_id": RUN_ID,
    "findings": [
        {"id": "a@utils.sol", "location": "utils.sol", "status": "confirmed"},
        {"id": "b@Fr.sol", "location": "Fr.sol", "status": "dismissed"},
    ],
    "poc_inputs": [{"finding_id": "a@utils.sol"}],
    "poc_runs": [{"request_id": "r1", "outcome": "confirmed", "attempts": 2}],
    "coverage": [
        {"kind": "llm_scan", "files_read": ["utils.sol", "Fr.sol"], "tool_calls": {"read_file": 9}, "llm_calls": 14},
        {"kind": "probe", "invariant": "sibling-parity", "hypotheses": 1},
    ],
    "target": {"name": "honk", "commit": "c" * 40},
}


# the same run as the engine dumps it since illumina #194: coverage rides the typed detector
# output, and the contract dumps every unset field as an explicit null
_NULLS = {"errored": None, "second_exploration_errored": None, "invariant": None, "hypotheses": None, "skipped": None}
STATE_V2 = {
    **{k: v for k, v in STATE.items() if k != "coverage"},
    "detector_output": {
        "artifact_type": "detector_output",
        "routes": [],
        "coverage": [
            {**_NULLS, "kind": "llm_scan", "detector": "w", "files_read": ["utils.sol", "Fr.sol"], "tool_calls": {"read_file": 9}, "llm_calls": 14},
            {**_NULLS, "kind": "probe", "detector": "w", "files_read": [], "tool_calls": {}, "llm_calls": 0, "invariant": "sibling-parity", "hypotheses": 1},
        ],
    },
}


@pytest.fixture(autouse=True)
def _ws(monkeypatch, tmp_path):
    monkeypatch.setenv(workspace.ENV_VAR, str(tmp_path))
    return tmp_path


def _fabricate(root: Path, *, state: dict | None = None, failed: bool = False, run_id: str = RUN_ID, legacy: bool = False) -> None:
    run_dir = workspace.run_dir(LABEL, run_id)
    run_dir.mkdir(parents=True)
    spec = RunSpec(run_id=run_id, label=LABEL, canary_id="cb-snap", pack="honk", target="t", win="griefing", seed=1)
    spec_payload = spec.model_dump()
    provenance = {"illumina_sha": "a" * 40, "training_set_sha": "b" * 40}
    if legacy:
        spec_payload["azimo_sha"] = spec_payload.pop("illumina_sha")
        provenance["azimo_sha"] = provenance.pop("illumina_sha")
    (run_dir / "runspec.json").write_text(json.dumps(spec_payload))
    (run_dir / "provenance.json").write_text(json.dumps(provenance))
    if failed:
        (run_dir / "error.json").write_text(json.dumps({"traceback": "RuntimeError: boom"}))
    if state is not None:
        (run_dir / "state.json").write_text(json.dumps(state))
    illumina_dir = workspace.illumina_cache() / "beam" / LABEL / run_id
    illumina_dir.mkdir(parents=True)
    (illumina_dir / "run.json").write_text(json.dumps({"models": {"detect": "anthropic:claude-sonnet-4-6"}, "code": {"commit": "a" * 40, "dirty": False}}))
    ledger.record("finished", spec, "0123456789ab", returncode=0 if not failed else 1, duration_s=612.3)


def test_harvest_assembles_the_row(tmp_path):
    _fabricate(tmp_path, state=STATE)
    row = harvest_run(LABEL, RUN_ID)
    assert row.run_id == RUN_ID and row.ok
    assert row.spec == "0123456789ab"
    assert (row.canary, row.win, row.seed) == ("cb-snap", "griefing", 1)
    assert row.illumina_sha == "a" * 40 and row.training_set_sha == "b" * 40
    assert row.target_commit == "c" * 40
    assert row.findings_by_status == {"confirmed": 1, "dismissed": 1}
    assert row.poc_inputs == 1 and row.poc_runs[0]["outcome"] == "confirmed"
    assert row.coverage.files_read == ["Fr.sol", "utils.sol"]
    assert row.coverage.llm_calls == 14 and row.coverage.tool_calls == {"read_file": 9}
    assert row.coverage.probes == 1 and row.coverage.hypotheses == 1
    assert row.coverage.errored == ""
    assert row.models == {"detect": "anthropic:claude-sonnet-4-6"}
    assert row.engine_commit == row.illumina_sha == "a" * 40 and row.engine_dirty is False  # what the engine says it ran
    assert row.duration_s == 612.3


def test_harvest_reads_pre_rename_artifacts(tmp_path):
    _fabricate(tmp_path, state=STATE, legacy=True)
    row = harvest_run(LABEL, RUN_ID)
    assert row.illumina_sha == row.azimo_sha == "a" * 40
    assert "illumina_sha" in row.model_dump() and "azimo_sha" not in row.model_dump()


def test_harvest_reads_coverage_from_the_detector_output(tmp_path):
    # the invalid gate must not trip on a healthy run just because the engine moved the channel
    _fabricate(tmp_path, state=STATE_V2)
    new = harvest_run(LABEL, RUN_ID).coverage
    assert new.scans == 1 and new.probes == 1 and new.hypotheses == 1
    assert new.files_read == ["Fr.sol", "utils.sol"] and new.llm_calls == 14 and new.errored == ""
    old_run = f"{LABEL}-cb-snap-griefing-s2"
    _fabricate(tmp_path, state=STATE, run_id=old_run)
    old = harvest_run(LABEL, old_run).coverage
    # the pre-#194 top-level shape harvests identically; only the per-branch copies differ, by the fields that shape lacked
    assert old.model_copy(update={"entries": []}) == new.model_copy(update={"entries": []})
    assert [e["kind"] for e in old.entries] == [e["kind"] for e in new.entries] == ["llm_scan", "probe"]


def test_harvest_a_failed_run(tmp_path):
    _fabricate(tmp_path, failed=True)  # no state.json at all
    row = harvest_run(LABEL, RUN_ID)
    assert not row.ok
    assert row.findings == [] and row.findings_by_status == {}
    assert row.coverage.llm_calls == 0


def test_harvest_tolerates_missing_illumina_run_json(tmp_path):
    _fabricate(tmp_path, state=STATE)
    (workspace.illumina_cache() / "beam" / LABEL / RUN_ID / "run.json").unlink()
    row = harvest_run(LABEL, RUN_ID)
    assert row.ok and row.models == {}


def test_harvest_execution_appends_each_run_once(tmp_path):
    _fabricate(tmp_path, state=STATE)
    _fabricate(tmp_path, state=STATE, run_id=f"{LABEL}-cb-snap-griefing-s2")
    new = harvest_execution(LABEL)
    assert {r.run_id for r in new} == {RUN_ID, f"{LABEL}-cb-snap-griefing-s2"}
    assert harvest_execution(LABEL) == []  # idempotent: a re-harvest adds nothing
    assert len(read_facts()) == 2
    assert read_facts()[0].coverage.llm_calls == 14


def test_harvest_execution_without_artifacts(tmp_path):
    assert harvest_execution("exp-nothing-here-20261103-1") == []


ROUTE = {
    "artifact_type": "route_outcome",
    "route_id": "sha256:r1",
    "route_family_id": "sha256:f1",
    "selected_path_id": "p-0",
    "bug_site": {"file": "src/Verifier.sol", "function_signature": "verify(bytes,bytes32[])", "source_range": {"file": "src/Verifier.sol", "start_line": 40, "end_line": 52}},
    "public_path": ["Verifier.verify"],
    "path_validated": False,
    "grounding_status": "unknown",
    "repair_attempts": 2,
    "repair_outcome": "exhausted",
    "emission": "not_forwarded",
    "unresolved_reasons": ["no public path"],
    "blocking_reasons": [],
    "evidence_files": ["src/Verifier.sol"],
    "suppression": {"route_fingerprint": "fp", "suppressed": True, "code": "duplicate-refuted", "message": "seen", "previous_route_id": "", "previous_proof_report_id": ""},
}


def _with_routes(routes) -> dict:
    return {**STATE_V2, "detector_output": {**STATE_V2["detector_output"], "routes": routes}}


def test_harvest_copies_each_route_with_its_verdicts(tmp_path):
    _fabricate(tmp_path, state=_with_routes([ROUTE, {"route_id": "sha256:r2", "bug_site": {"file": "a.sol", "function_signature": "f()"}}]))
    full, bare = harvest_run(LABEL, RUN_ID).routes
    assert (full.route_id, full.route_family_id, full.selected_path_id) == ("sha256:r1", "sha256:f1", "p-0")
    assert (full.file, full.function, full.lines) == ("src/Verifier.sol", "verify(bytes,bytes32[])", (40, 52))
    assert full.path_validated is False and full.grounding_status == "unknown"
    assert (full.repair_attempts, full.repair_outcome, full.emission) == (2, "exhausted", "not_forwarded")
    assert full.unresolved_reasons == ["no public path"] and full.public_path == ["Verifier.verify"]
    assert full.suppressed is True and full.suppression_code == "duplicate-refuted"
    # a verdict the engine did not write stays "not recorded" — never False, never a status
    assert bare.path_validated is None and bare.suppressed is None and bare.repair_attempts is None and bare.lines is None
    assert (bare.grounding_status, bare.repair_outcome, bare.emission) == ("", "", "")


@pytest.mark.parametrize("state", [STATE, STATE_V2, _with_routes(None), _with_routes("nope"), _with_routes(["nope", {"bug_site": None, "suppression": "x"}])])
def test_harvest_reads_any_route_shape_without_failing(tmp_path, state):
    _fabricate(tmp_path, state=state)
    routes = harvest_run(LABEL, RUN_ID).routes
    assert all(r.file == "" and r.path_validated is None for r in routes) and len(routes) <= 1


def test_the_route_reader_matches_the_pinned_engines_contract(tmp_path):
    # pin-drift tripwire: a route built and dumped by the engine itself must leave no verdict unread
    import subprocess

    from illumina_lab import facts
    from illumina_lab import illumina_interface as illumina

    python = illumina.root() / ".venv" / "bin" / "python"
    if not python.is_file():
        pytest.skip("illumina venv missing — set up the engine env: cd vendor/illumina && uv sync")
    code = (
        "import json; from illumina.core.exploit.contract import RouteOutcome, RouteSuppression, ResolvedSite, SourceRange\n"
        "r = RouteOutcome(route_id='r', route_family_id='f', selected_path_id='p', public_path=('A.f',), path_validated=True,"
        " bug_site=ResolvedSite(file='A.sol', function_signature='f()', source_range=SourceRange(file='A.sol', start_line=3, end_line=9)),"
        " grounding_status='grounded_candidate', repair_attempts=1, repair_outcome='succeeded', emission='forwarded_to_decider',"
        " unresolved_reasons=('u',), blocking_reasons=('b',), evidence_files=('A.sol',),"
        " suppression=RouteSuppression(route_fingerprint='x', suppressed=False, code='c', message='m'))\n"
        "print(json.dumps({'route': r.model_dump(mode='json'), 'fields': sorted(RouteOutcome.model_fields)}))"
    )
    proc = subprocess.run([str(python), "-c", code], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"the engine's route contract moved — re-read it and update facts.RouteFacts:\n{proc.stderr[-800:]}"
    out = json.loads(proc.stdout)
    assert facts._route(out["route"]) == facts.RouteFacts(
        route_id="r", route_family_id="f", file="A.sol", function="f()", lines=(3, 9), selected_path_id="p", public_path=["A.f"],
        path_validated=True, grounding_status="grounded_candidate", repair_attempts=1, repair_outcome="succeeded", emission="forwarded_to_decider",
        unresolved_reasons=["u"], blocking_reasons=["b"], evidence_files=["A.sol"], suppressed=False, suppression_code="c",
    )  # fmt: skip
    known = {"artifact_type", "schema_version", "illumina_contract_schema_version", "route_id", "route_family_id", "selected_path_id", "bug_site", "public_path",
             "path_validated", "grounding_status", "repair_attempts", "repair_outcome", "emission", "unresolved_reasons", "blocking_reasons", "evidence_files", "suppression"}  # fmt: skip
    assert set(out["fields"]) <= known, f"the engine records route fields harvest does not copy: {sorted(set(out['fields']) - known)}"


def test_harvest_copies_the_engines_failure_codes(tmp_path):
    state = {**STATE_V2, "detector_output": {"routes": [], "coverage": [
        {**_NULLS, "kind": "llm_scan", "detector": "w", "errored": "429 from the provider", "errored_category": "provider"},
        {**_NULLS, "kind": "probe", "detector": "w", "invariant": "sibling-parity", "hypotheses": 0},
    ]}}  # fmt: skip
    _fabricate(tmp_path, state=state)
    run_json = workspace.illumina_cache() / "beam" / LABEL / RUN_ID / "run.json"
    failure = {"stage": "detect", "node": "explore", "category": "provider", "message": "429"}
    run_json.write_text(json.dumps({"schema_version": 2, "error_category_version": 1, "error_category": None, "failures": [failure], "models": {}}))
    row = harvest_run(LABEL, RUN_ID)
    assert (row.run_schema_version, row.error_category_version, row.error_category, row.failures) == (2, 1, "", [failure])
    assert (row.coverage.errored, row.coverage.errored_category) == ("429 from the provider", "provider")
    assert [(e["kind"], e["errored_category"]) for e in row.coverage.entries] == [("llm_scan", "provider"), ("probe", None)]


def test_a_run_without_codes_harvests_as_carrying_none(tmp_path):
    _fabricate(tmp_path, state=STATE)  # the pre-#253 shape: no versions, no failures, no categories
    row = harvest_run(LABEL, RUN_ID)
    assert (row.run_schema_version, row.error_category_version, row.error_category, row.failures) == (0, 0, "", [])
    assert row.coverage.errored_category == ""


def test_rebuild_gives_old_rows_the_new_fields_and_keeps_orphans(tmp_path):
    from illumina_lab import facts

    gone = f"{LABEL}-cb-snap-griefing-s2"
    _fabricate(tmp_path, state=STATE_V2)
    _fabricate(tmp_path, state=STATE_V2, run_id=gone)
    harvest_execution(LABEL)
    # the first run's state gains a route after its row was written; the second run's artifacts vanish
    (workspace.run_dir(LABEL, RUN_ID) / "state.json").write_text(json.dumps(_with_routes([ROUTE])))
    import shutil

    shutil.rmtree(workspace.run_dir(LABEL, gone))
    late = f"{LABEL}-cb-snap-griefing-s3"
    _fabricate(tmp_path, state=STATE_V2, run_id=late)  # recorded but never harvested
    assert harvest_execution(LABEL) and read_facts()[0].routes == []  # plain harvest leaves an existing row alone

    assert facts.rebuild() == (2, 1)
    rows = read_facts()
    assert [r.run_id for r in rows] == [RUN_ID, gone, late]
    assert len(rows[0].routes) == 1 and rows[1].routes == []
    assert facts.rebuild() == (2, 1) and [r.run_id for r in read_facts()] == [RUN_ID, gone, late]  # idempotent


def test_harvest_command_rebuilds_and_reports(tmp_path, capsys):
    from illumina_lab import cli

    _fabricate(tmp_path, state=_with_routes([ROUTE]))
    assert cli.main(["harvest"]) == 0
    assert "1 row(s) re-derived" in capsys.readouterr().out and len(read_facts()[0].routes) == 1


def test_rebuild_on_an_empty_workspace_writes_nothing(tmp_path):
    from illumina_lab import facts

    assert facts.rebuild() == (0, 0) and not workspace.facts_path().exists()
