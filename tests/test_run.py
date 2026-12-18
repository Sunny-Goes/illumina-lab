"""`illumina-lab run` tests — the whole pipeline over synthetic stores and the fake driver. Offline."""

import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from illumina_lab import cli, facts, illumina_interface, workspace
from illumina_lab.experiment import ExperimentError
from illumina_lab.judge import attribute, replay
from illumina_lab.orchestrator import ledger, run
from illumina_lab.orchestrator.runner import LocalRunner

SHA = "e" * 40
NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)
FAKES = Path(__file__).parent


def _canary(store: Path, snapshot: str, *, fix: bool = False) -> None:
    d = store / "canaries" / "cb" / snapshot
    d.mkdir(parents=True)
    (d / "canary.json").write_text(json.dumps({"id": f"cb-{snapshot}", "pack": "honk", "target": "t", "snapshot_sha": SHA}))
    bug = {"id": "b1", "files": ["A.sol"], "win": "griefing"}
    if fix:
        (d / "fixes").mkdir()
        (d / "fixes" / "b1.patch").write_text("")
        bug["fix"] = "fixes/b1.patch"
    (d / "bugs.json").write_text(json.dumps([bug]))


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A workspace, a canary store, an engine checkout with a pack store, and both pins stubbed."""
    store, engine = tmp_path / "store", tmp_path / "engine"
    for snapshot in ("snap", "doze", "invalid", "errored", "fail", "flaky"):
        _canary(store, snapshot)
    _canary(store, "poc", fix=True)
    pack = engine / "store" / "packs" / "honk"
    (pack / "targets").mkdir(parents=True)
    (pack / "pack.json").write_text(json.dumps({"name": "honk"}))
    (pack / "targets" / "t.json").write_text(json.dumps({"commit": SHA, "in_scope": ["A.sol"]}))
    (pack / "win_conditions.json").write_text(json.dumps([{"id": "griefing"}, {"id": "theft-of-gas"}]))
    monkeypatch.setenv(workspace.ENV_VAR, str(tmp_path / "ws"))
    monkeypatch.setenv("ILAB_CANARY_STORE", str(store))
    monkeypatch.setenv("FAKE_DRIVER_FLAKY", str(tmp_path / "flaky-seen"))
    monkeypatch.setattr(illumina_interface, "root", lambda: engine)
    monkeypatch.setattr(illumina_interface, "pin_sha", lambda path: ("a" if Path(path) == engine else "b") * 40)
    monkeypatch.setattr(illumina_interface, "dirty", lambda path: False)
    monkeypatch.setattr(replay, "forge_binary", lambda: "forge")
    return tmp_path


def _spec(lab: Path, canaries: list[str], wins: list[str] | None = None, seeds: int = 1) -> Path:
    path = lab / "exp.json"
    path.write_text(json.dumps({"name": "smoke", "canaries": canaries, "wins": wins or ["griefing"], "seeds": seeds}))
    return path


def _go(path: Path, **kwargs):
    lines: list[str] = []
    runner = LocalRunner(timeout_s=20, python=Path(sys.executable), module="fake_driver", pythonpath=[FAKES])
    report = run.run_experiment(path, runner=runner, now=NOW, out=lines.append, **kwargs)
    return report, lines


def test_runs_the_matrix_end_to_end(lab):
    report, lines = _go(_spec(lab, ["cb-snap"], ["theft-of-gas", "griefing"]))
    assert report.ok and report.skipped == 0 and len(report.planned) == 2
    assert [(c.win, c.status) for c in report.cells] == [("griefing", "valid"), ("theft-of-gas", "valid")]
    assert len(facts.read_facts()) == 2 and all(r.spec == report.spec_hash for r in facts.read_facts())
    record = json.loads(workspace.execution_record_path(report.label).read_text())
    assert record["spec_hash"] == report.spec_hash and record["spec"]["name"] == "smoke"
    assert record["illumina_sha"] == "a" * 40 and record["training_set_sha"] == "b" * 40
    assert any("finished" in line for line in lines)


def test_a_rerun_skips_finished_cells_even_after_attribution(lab):
    path = _spec(lab, ["cb-snap"])
    first, _ = _go(path)
    assert "attributed" in [r["event"] for r in ledger.events()]  # the judge marked the run after it finished
    again, lines = _go(path)
    assert again.planned == [] and again.skipped == 1 and again.ok
    assert again.cells[0].run_id == first.cells[0].run_id  # the summary is the spec's, not this execution's
    assert workspace.execution_labels() == [first.label]  # nothing to run: no new execution is minted
    assert len(facts.read_facts()) == 1


def test_a_rerun_completes_an_execution_that_died_before_harvest(lab, monkeypatch):
    # issue #12: the beams finished (tokens spent), then attribution raised; the cells must not be stranded
    path = _spec(lab, ["cb-snap", "cb-invalid"])
    real = attribute.attribute_execution
    monkeypatch.setattr(attribute, "attribute_execution", lambda label, **kw: (_ for _ in ()).throw(OSError("replay blew up")))
    with pytest.raises(OSError):
        _go(path)
    assert facts.read_facts() == [] and len(ledger.finished_cells(ledger.events()[0]["spec"])) == 2
    monkeypatch.setattr(attribute, "attribute_execution", real)
    again, lines = _go(path)
    assert any("completed 2 run(s)" in line for line in lines)
    assert {c.canary: c.status for c in again.cells}["cb-snap"] == "valid"
    assert len(again.planned) == 1 and "cb-invalid" in again.planned[0]  # the stranded never-hunted run re-queued at once
    assert len(facts.read_facts()) == 3


def test_harvest_keeps_the_runner_outcome_after_attribution(lab):
    _go(_spec(lab, ["cb-snap"]))
    row = facts.read_facts()[0]
    assert row.duration_s > 0  # attributed comes last in the ledger; duration lives on the finished row


def test_a_run_that_never_hunted_is_invalid_and_requeues(lab):
    path = _spec(lab, ["cb-invalid", "cb-snap"])
    report, _ = _go(path)
    assert not report.ok
    assert {c.canary: c.status for c in report.cells} == {"cb-invalid": "invalid", "cb-snap": "valid"}
    again, _ = _go(path)
    assert len(again.planned) == 1 and "cb-invalid" in again.planned[0] and again.skipped == 1
    assert again.label.endswith("-2")


def test_a_run_whose_scan_errored_is_invalid(lab):
    # found by the first live run: no provider key, the engine exits 0 with an errored scan record
    path = _spec(lab, ["cb-errored"])
    report, _ = _go(path)
    assert not report.ok and report.cells[0].status == "invalid" and "Connection error" in report.cells[0].errored
    assert "scan errored" in ledger.state_by_run()[report.cells[0].run_id]["reason"]
    assert len(_go(path)[0].planned) == 1  # and it re-queues


def test_parallel_runs_are_timed_and_reaped_on_their_own(lab):
    # issue #15: cb-doze sorts first and sleeps 2 s; cb-snap behind it used to be charged the same 2 s
    report, lines = _go(_spec(lab, ["cb-doze", "cb-snap"]), parallel=2)
    assert report.ok
    durations = {row.canary: row.duration_s for row in facts.read_facts()}
    assert durations["cb-doze"] >= 2.0 and durations["cb-snap"] < 1.5
    ended = [line for line in lines if line.startswith("  finished")]
    assert "cb-snap" in ended[0] and "cb-doze" in ended[1]  # the short run is reaped first


def test_the_pool_respects_the_cap(lab, tmp_path, monkeypatch):
    markers = tmp_path / "markers.txt"
    monkeypatch.setenv("FAKE_DRIVER_MARKERS", str(markers))
    _go(_spec(lab, ["cb-snap"], seeds=3), attribute_runs=False)  # parallel 1: strictly serial
    lines = markers.read_text().splitlines()
    assert [line.split()[0] for line in lines] == ["start", "end"] * 3


def test_the_summary_reads_the_latest_judgment(lab, monkeypatch):
    # harvested without attribution, judged later: the frozen facts row has no verdicts, the log does
    path = _spec(lab, ["cb-poc"])
    first, _ = _go(path, attribute_runs=False)
    assert first.cells[0].verdicts == []
    monkeypatch.setattr(attribute.replay, "run", lambda workspace, **kw: {"result": "win" if kw.get("patch") is None else "fail"})
    attribute.attribute_execution(first.label)
    assert _go(path)[0].cells[0].verdicts == ["confirmed:b1"]
    monkeypatch.setattr(attribute.replay, "run", lambda workspace, **kw: {"result": "win"})
    attribute.attribute_execution(first.label, force=True)  # new ground truth: the fix no longer kills it
    assert _go(path)[0].cells[0].verdicts == ["candidate-new-bug"]
    assert facts.read_facts()[0].attributions == []  # the facts row is not rewritten


def test_a_failed_cell_is_reported_and_retried(lab):
    path = _spec(lab, ["cb-fail"])
    report, lines = _go(path)
    assert not report.ok and report.cells[0].status == "failed"
    assert any("FAILED" in line and "driver.log" in line for line in lines)
    again, _ = _go(path)
    assert len(again.planned) == 1


def test_the_summary_takes_the_best_run_across_executions(lab):
    path = _spec(lab, ["cb-flaky"])
    first, _ = _go(path)
    assert first.cells[0].status == "invalid"
    again, _ = _go(path)
    assert again.ok and again.cells[0].status == "valid" and again.cells[0].run_id.startswith(again.label)
    assert len(facts.read_facts()) == 2  # both runs stay on file; the view picks the valid one


def test_attribution_verdicts_reach_the_report(lab, monkeypatch):
    monkeypatch.setattr(attribute.replay, "run", lambda workspace, **kw: {"result": "win" if kw.get("patch") is None else "fail"})
    report, _ = _go(_spec(lab, ["cb-poc"]))
    assert report.cells[0].verdicts == ["confirmed:b1"]
    lines: list[str] = []
    run.print_summary(report, out=lines.append)
    assert any("attribution: confirmed:b1" in line for line in lines)


def test_no_attribute_skips_the_judge(lab, monkeypatch):
    monkeypatch.setattr(replay, "forge_binary", lambda: None)  # no forge needed when not attributing
    report, _ = _go(_spec(lab, ["cb-snap"]), attribute_runs=False)
    assert report.ok and "attributed" not in [r["event"] for r in ledger.events()]
    lines: list[str] = []
    run.print_summary(report, out=lines.append)
    assert any("not attributed" in line for line in lines)


def test_the_summary_says_when_a_canary_has_no_fix_patches(lab):
    report, _ = _go(_spec(lab, ["cb-snap"]))
    lines: list[str] = []
    run.print_summary(report, out=lines.append)
    assert any("no fix patches for this canary" in line for line in lines)


def test_dry_run_prints_the_plan_and_writes_nothing(lab):
    report, lines = _go(_spec(lab, ["cb-snap"], seeds=2), dry_run=True)
    assert report.dry_run and len(report.planned) == 2 and report.blockers == []
    assert sum("would run" in line for line in lines) == 2
    assert not (lab / "ws").exists()
    assert [c.status for c in report.cells] == ["not-run", "not-run"]


def test_a_dirty_checkout_blocks_the_run(lab, monkeypatch):
    monkeypatch.setattr(illumina_interface, "dirty", lambda path: True)
    path = _spec(lab, ["cb-snap"])
    with pytest.raises(ExperimentError, match="uncommitted changes"):
        _go(path)
    assert not (lab / "ws").exists()
    dry, lines = _go(path, dry_run=True)
    assert len(dry.blockers) == 2 and any("BLOCKED" in line for line in lines)  # engine + canary store
    report, _ = _go(path, allow_dirty=True)
    assert report.ok and json.loads(workspace.execution_record_path(report.label).read_text())["allow_dirty"] is True


def test_missing_forge_blocks_only_when_attributing(lab, monkeypatch):
    monkeypatch.setattr(replay, "forge_binary", lambda: None)
    with pytest.raises(ExperimentError, match="forge not found"):
        _go(_spec(lab, ["cb-snap"]))


def test_a_detector_only_experiment_runs_without_forge_and_attributes_nothing(lab, monkeypatch):
    # D31: no PoC is built, so there is nothing to replay
    monkeypatch.setattr(replay, "forge_binary", lambda: None)
    path = lab / "exp.json"
    path.write_text(json.dumps({"name": "smoke", "canaries": ["cb-poc"], "wins": ["griefing"], "stop_after": "detector"}))
    report, lines = _go(path)
    assert report.ok and not report.attributed
    assert any("stops after the detector" in line for line in lines)
    assert json.loads(workspace.execution_record_path(report.label).read_text())["spec"]["stop_after"] == "detector"
    runspec = json.loads((workspace.run_dir(report.label, report.planned[0]) / "runspec.json").read_text())
    assert runspec["stop_after"] == "detector"


def test_a_spec_the_stores_reject_never_starts(lab):
    with pytest.raises(ExperimentError, match="unknown canary"):
        _go(_spec(lab, ["nope-nope"]), dry_run=True)
    assert not (lab / "ws").exists()


def test_cli_exit_codes(lab, monkeypatch, capsys):
    fake = LocalRunner(timeout_s=20, python=Path(sys.executable), module="fake_driver", pythonpath=[FAKES])
    monkeypatch.setattr(run, "LocalRunner", lambda **kwargs: fake)
    path = _spec(lab, ["cb-snap"])
    assert cli.main(["run", str(path), "--dry-run"]) == 2  # the engine venv does not exist yet
    assert "engine venv is missing" in capsys.readouterr().out
    python = lab / "engine" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    assert cli.main(["run", str(path), "--dry-run"]) == 0
    assert cli.main(["run", str(path), "--dry-run", "--azimo", str(lab / "engine")]) == 0
    assert cli.main(["run", str(path)]) == 0
    assert "VALID" in capsys.readouterr().out
    assert cli.main(["run", str(_spec(lab, ["cb-invalid"]))]) == 1  # ran, but no valid run: never about caught/missed
    assert cli.main(["run", str(lab / "missing.json")]) == 2


def test_run_ids_the_engine_would_reject_are_refused_before_spawning(lab):
    # issue #18: the engine caps supplied run ids; a long name used to fail every cell after spawn
    path = lab / "exp.json"
    path.write_text(json.dumps({"name": "n" * 100, "canaries": ["cb-snap"], "wins": ["griefing"]}))
    for dry_run in (True, False):
        with pytest.raises(ExperimentError, match="exceed the engine's 128-character limit"):
            _go(path, dry_run=dry_run)
    assert ledger.events() == []


def test_the_engine_and_the_store_are_run_inputs(lab, monkeypatch):
    # D26: a second engine checkout and a second canary store, named by directory
    other_engine, other_store = lab / "engine2", lab / "store2"
    shutil.copytree(lab / "engine", other_engine)
    shutil.copytree(lab / "store", other_store)
    monkeypatch.setattr(illumina_interface, "pin_sha", lambda path: {"engine": "a", "engine2": "c", "store": "b", "store2": "d"}[Path(path).name] * 40)
    path = _spec(lab, ["cb-snap"])
    default, _ = _go(path)
    other, lines = _go(path, illumina=str(other_engine), training_set=str(other_store))
    assert (default.illumina_sha, default.training_set_sha) == ("a" * 40, "b" * 40)
    assert (other.illumina_sha, other.training_set_sha) == ("c" * 40, "d" * 40)
    assert other.spec_hash != default.spec_hash and len(other.planned) == 1  # a different experiment: nothing dedupes
    assert any("engine: illumina cccccccccccc" in line and "engine2" in line for line in lines)
    record = json.loads(workspace.execution_record_path(other.label).read_text())
    assert record["illumina_source"] == str(other_engine) and record["training_set_source"] == str(other_store)
    runspec = json.loads((workspace.run_dir(other.label, other.planned[0]) / "runspec.json").read_text())
    assert runspec["illumina_sha"] == "c" * 40  # the cell carries the engine commit it must run on
    assert os.environ.get(illumina_interface.ENV_VAR) is None  # the choice does not outlive the run
    assert _go(path)[0].planned == []  # and the default pair still dedupes against its own runs


def test_pre_rename_engine_keyword_names_the_same_experiment(lab):
    path = _spec(lab, ["cb-snap"])
    canonical, _ = _go(path, dry_run=True)
    legacy, _ = _go(path, dry_run=True, azimo=str(lab / "engine"))
    assert legacy.spec_hash == canonical.spec_hash and legacy.planned == canonical.planned
    with pytest.raises(ExperimentError, match="name different engines"):
        _go(path, dry_run=True, illumina=str(lab / "engine"), azimo="other")


def test_a_run_the_engine_says_ran_other_code_is_invalid(lab):
    row = facts.FactsRow(run_id="r", label="l", ok=True, illumina_sha="a" * 40, engine_commit="f" * 40, coverage=facts.CoverageFacts(scans=1))
    assert "the engine reports it ran commit ffffffffffff" in run.invalid_reason(row)
    assert run.invalid_reason(row.model_copy(update={"engine_commit": "a" * 40})) == ""
    assert run.invalid_reason(row.model_copy(update={"engine_commit": ""})) == ""  # engines before illumina #226 report nothing

