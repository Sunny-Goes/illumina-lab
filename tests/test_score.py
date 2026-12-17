"""`illumina-lab score` tests — the pipeline's results read back and scored. Offline, fake driver."""

import json

import pytest
from test_run import _go, _spec, lab  # noqa: F401 — the synthetic lab fixture and its helpers

from illumina_lab import cli, compare, health, identity, score, workspace
from illumina_lab.experiment import ExperimentError
from illumina_lab.judge import attribute


def _kill_with_the_fix(monkeypatch):
    monkeypatch.setattr(attribute.replay, "run", lambda workspace, **kw: {"result": "win" if kw.get("patch") is None else "fail"})


def test_a_confirmed_poc_scores_the_bug_caught(lab, monkeypatch):  # noqa: F811
    _kill_with_the_fix(monkeypatch)
    path = _spec(lab, ["cb-poc", "cb-snap"])
    report, _ = _go(path)
    result = score.score_experiment(identity.from_file(path))
    assert (result.numerator, result.denominator, result.value) == (1, 1, 1.0) and result.complete
    by = {(b.canary, b.bug): b.status for b in result.bugs}
    assert by == {("cb-poc", "b1"): "caught", ("cb-snap", "b1"): "not-scoreable"}  # cb-snap's bug has no fix patch
    assert score.score_experiment(identity.from_hash(report.spec_hash[:8])) == result  # the hash names the same experiment


def test_the_score_follows_a_re_attribution(lab, monkeypatch):  # noqa: F811
    _kill_with_the_fix(monkeypatch)
    path = _spec(lab, ["cb-poc"])
    report, _ = _go(path)
    monkeypatch.setattr(attribute.replay, "run", lambda workspace, **kw: {"result": "win"})  # new ground truth: the fix no longer kills it
    attribute.attribute_execution(report.label, force=True)
    result = score.score_experiment(identity.from_file(path))
    assert (result.numerator, result.denominator) == (0, 1) and result.bugs[0].status == "missed"


def test_an_invalid_cell_leaves_its_bugs_unmeasured(lab, monkeypatch):  # noqa: F811
    path = _spec(lab, ["cb-invalid"])
    _go(path)
    result = score.score_experiment(identity.from_file(path))
    assert result.value is None and not result.complete and result.cells["invalid"] == 1


def test_a_run_harvested_without_attribution_is_not_a_miss(lab, monkeypatch):  # noqa: F811
    path = _spec(lab, ["cb-poc"])
    report, _ = _go(path, attribute_runs=False)
    result = score.score_experiment(identity.from_file(path))
    assert result.bugs[0].status == "not-measured" and result.unjudged_runs == report.planned
    _kill_with_the_fix(monkeypatch)
    attribute.attribute_execution(report.label)
    assert score.score_experiment(identity.from_file(path)).numerator == 1  # judged later, counted then


def test_the_bugs_come_from_the_experiments_own_store(lab, monkeypatch):  # noqa: F811
    # the score must be judged against the training-set commit of the identity, not today's default
    _kill_with_the_fix(monkeypatch)
    path = _spec(lab, ["cb-poc"])
    _go(path)
    experiment = identity.from_file(path)
    bugs = lab / "store" / "canaries" / "cb" / "poc" / "bugs.json"
    assert experiment.store.root == lab / "store" and score.gather(experiment).bugs["cb-poc"][0].fix == "fixes/b1.patch"
    bugs.write_text(json.dumps([{"id": "b1", "files": ["A.sol"], "win": "griefing"}]))  # the store loses its fix patch
    assert score.score_experiment(experiment).bugs[0].status == "not-scoreable"


def test_an_unknown_hash_or_metric_is_refused(lab):  # noqa: F811
    with pytest.raises(ExperimentError, match="no experiment with spec hash"):
        identity.from_hash("deadbeef")
    with pytest.raises(ExperimentError, match="8 or more hex"):
        identity.from_hash("ab")


def test_cli(lab, monkeypatch, capsys):  # noqa: F811
    _kill_with_the_fix(monkeypatch)
    path = _spec(lab, ["cb-poc", "cb-invalid"])
    report, _ = _go(path)
    assert cli.main(["score", str(path)]) == 0  # a score was produced; its value never sets the exit code
    out = capsys.readouterr().out
    assert "strict-recall: 1/1 (100.0%)" in out and "INCOMPLETE" in out
    assert "caught        b1   1 of 1 seed(s)" in out and "not scoreable 1 bug(s) without a fix patch: b1" in out
    assert cli.main(["score", report.spec_hash, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["numerator"] == 1
    assert cli.main(["score", "deadbeef"]) == 2 and "no experiment with spec hash" in capsys.readouterr().out
    assert cli.main(["score", str(path), "--fitness", "vibes"]) == 2 and "unknown fitness" in capsys.readouterr().out
    assert cli.main(["score", report.spec_hash, "--illumina", "main"]) == 2  # a hash already names both commits


def test_pre_rename_workspace_remains_readable(lab, monkeypatch, capsys):  # noqa: F811
    _kill_with_the_fix(monkeypatch)
    path = _spec(lab, ["cb-poc"])
    report, _ = _go(path)
    record_path = workspace.execution_record_path(report.label)
    record = json.loads(record_path.read_text())
    record["azimo_sha"] = record.pop("illumina_sha")
    record["azimo_source"] = record.pop("illumina_source")
    record_path.write_text(json.dumps(record))
    rows = []
    for line in workspace.facts_path().read_text().splitlines():
        row = json.loads(line)
        row["azimo_sha"] = row.pop("illumina_sha")
        rows.append(json.dumps(row))
    workspace.facts_path().write_text("\n".join(rows) + "\n")

    experiment = identity.from_hash(report.spec_hash)
    assert experiment.illumina_sha == experiment.azimo_sha == "a" * 40
    assert score.score_experiment(experiment).numerator == 1
    assert len(health.report(experiment)) == 1
    assert compare.compare(experiment, identity.from_file(path)).baseline.illumina_sha == "a" * 40
    assert cli.main(["score", str(path), "--azimo", str(lab / "engine")]) == 0
    capsys.readouterr()
    assert cli.main(["health", str(path), "--azimo", str(lab / "engine"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["illumina_sha"] == "a" * 40


def test_run_prints_the_score(lab, monkeypatch, capsys):  # noqa: F811
    import sys
    from pathlib import Path

    from illumina_lab.orchestrator import run
    from illumina_lab.orchestrator.runner import LocalRunner

    _kill_with_the_fix(monkeypatch)
    fake = LocalRunner(timeout_s=20, python=Path(sys.executable), module="fake_driver", pythonpath=[Path(__file__).parent])
    monkeypatch.setattr(run, "LocalRunner", lambda **kwargs: fake)
    python = lab / "engine" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    assert cli.main(["run", str(_spec(lab, ["cb-poc"]))]) == 0
    out = capsys.readouterr().out
    assert "strict-recall: 1/1 (100.0%)" in out and "details: illumina-lab score " in out
    assert workspace.facts_path().is_file()
