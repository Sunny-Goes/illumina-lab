"""`illumina-lab compare` tests — two experiments side by side. Offline, fake driver."""

import json
import shutil
from pathlib import Path

import pytest
from test_controls import STUCK, _give_routes
from test_run import _go, _spec, lab  # noqa: F401 — the synthetic lab fixture and its helpers

from illumina_lab import cli, compare, identity, illumina_interface
from illumina_lab.judge import attribute

MIXED = [STUCK, {**STUCK, "path_validated": True, "grounding_status": "grounded_candidate", "repair_outcome": "not_needed", "emission": "forwarded_to_decider"}, {**STUCK, "grounding_status": "unreachable"}]


@pytest.fixture
def two_engines(lab, monkeypatch):  # noqa: F811
    """A second engine directory at another commit, so one file can be run as two experiments."""
    other = lab / "engine2"
    shutil.copytree(lab / "engine", other)
    monkeypatch.setattr(illumina_interface, "pin_sha", lambda path: {"engine": "a", "engine2": "c"}.get(Path(path).name, "b") * 40)
    return lab, str(other)


def _replays(monkeypatch, *, fix_kills: bool) -> None:
    monkeypatch.setattr(attribute.replay, "run", lambda workspace, **kw: {"result": "win" if kw.get("patch") is None or not fix_kills else "fail"})


def _both(two_engines, monkeypatch, canaries, **spec):
    """Run one file on both engines: the baseline misses the bug and is stuck, the candidate catches it."""
    root, other = two_engines
    path = _spec(root, canaries, **spec)
    _replays(monkeypatch, fix_kills=False)
    base, _ = _go(path)
    _replays(monkeypatch, fix_kills=True)
    cand, _ = _go(path, illumina=other)
    assert base.spec_hash != cand.spec_hash
    _give_routes(base.label, [STUCK] * 3)
    _give_routes(cand.label, MIXED)
    return path, other, base, cand


def test_compares_the_same_file_on_two_engines(two_engines, monkeypatch):
    path, other, base, cand = _both(two_engines, monkeypatch, ["cb-poc", "cb-flaky", "cb-invalid"])
    c = compare.compare(identity.from_hash(base.spec_hash), identity.from_hash(cand.spec_hash))
    assert c.differs == ["engine commit"] and c.warnings == []
    assert (c.baseline.illumina_sha, c.candidate.illumina_sha) == ("a" * 40, "c" * 40)
    # the flaky cell was invalid on the baseline only, the invalid one on both: neither is compared
    assert [(x.canary, x.baseline, x.candidate, x.common) for x in c.cells] == [
        ("cb-flaky", "invalid", "valid", False),
        ("cb-invalid", "invalid", "invalid", False),
        ("cb-poc", "valid", "valid", True),
    ]
    assert (c.score.baseline.numerator, c.score.baseline.denominator) == (0, 1)
    assert (c.score.candidate.numerator, c.score.candidate.denominator) == (1, 1)
    assert [(x.bug, x.baseline, x.candidate) for x in c.score.changes if x.canary == "cb-poc"] == [("b1", "missed", "caught")]
    (r2,) = c.health
    assert (r2.requirement, r2.baseline.answer, r2.baseline.routes, r2.candidate.routes) == ("R2", "fail", 3, 3)
    steps = {a.step: (a.answer, b.answer) for a, b in zip(r2.baseline.steps, r2.candidate.steps, strict=True)}
    assert steps["grounding"] == ("fail", "pass") and steps["emission"] == ("fail", "pass") and steps["repair"] == ("fail", "pass")
    # the file form names the same two experiments
    assert cli.main(["compare", str(path), "--baseline", str(two_engines[0] / "engine"), "--candidate", other, "--json"]) == 0


def test_a_cell_valid_on_one_side_only_does_not_move_the_numbers(two_engines, monkeypatch):
    # the candidate's extra valid cell (cb-flaky) holds routes too; they must not enter its health
    _, _, base, cand = _both(two_engines, monkeypatch, ["cb-poc", "cb-flaky"])
    c = compare.compare(identity.from_hash(base.spec_hash), identity.from_hash(cand.spec_hash))
    assert c.candidate.valid_runs == 2 and c.health[0].candidate.valid_runs == 1 and c.health[0].candidate.routes == 3


def test_prints_both_sides_and_what_moved(two_engines, monkeypatch, capsys):
    _, _, base, cand = _both(two_engines, monkeypatch, ["cb-poc", "cb-flaky"])
    capsys.readouterr()
    assert cli.main(["compare", base.spec_hash, cand.spec_hash[:8]]) == 0
    out = capsys.readouterr().out
    assert f"baseline   smoke  spec {base.spec_hash}  illumina aaaaaaaaaaaa" in out and "differs in: engine commit" in out
    assert "cells: 1 valid on both sides, 1 left out" in out
    assert "  left out  cb-flaky × griefing   baseline invalid, candidate valid" in out
    assert "strict-recall: 0/1 (0.0%)  →  1/1 (100.0%)   over the 1 common cell(s)" in out and "  missed → caught   cb-poc / b1" in out
    # every step that recorded verdicts moved to a pass; suppression recorded none, so the control is "no data", not a pass
    assert "R2 constant-verdict: FAIL → no data   3 and 3 route(s), over the 1 common cell(s)" in out
    assert "  ≠ grounding        FAIL     unknown 3             →   pass     grounded_candidate 1, unknown 1, unreachable 1" in out
    assert "    suppression      no data  no verdict recorded   →   no data  no verdict recorded" in out
    assert "not which side is better" in out


def test_no_common_cell_says_so(two_engines, monkeypatch, capsys):
    root, other = two_engines
    path = _spec(root, ["cb-flaky"])
    base, _ = _go(path)  # invalid the first time
    cand, _ = _go(path, illumina=other)
    capsys.readouterr()
    assert cli.main(["compare", base.spec_hash, cand.spec_hash]) == 0
    out = capsys.readouterr().out
    assert "cells: 0 valid on both sides, 1 left out" in out and "nothing to compare" in out and "strict-recall: nothing to divide by  →  nothing to divide by" in out


def test_the_same_experiment_twice_is_flagged(lab, capsys):  # noqa: F811
    path = _spec(lab, ["cb-snap"])
    report, _ = _go(path)
    c = compare.compare(identity.from_hash(report.spec_hash), identity.from_file(path))
    assert c.differs == [] and "the same experiment" in c.warnings[0]
    capsys.readouterr()
    assert cli.main(["compare", report.spec_hash, str(path)]) == 0 and "differs in: nothing" in capsys.readouterr().out


def test_every_difference_between_the_identities_is_named(two_engines):
    root, other = two_engines
    one = identity.from_file(_spec(root, ["cb-snap"]))
    path = root / "other.json"
    path.write_text(json.dumps({"name": "smoke", "canaries": ["cb-snap", "cb-poc"], "wins": ["griefing"], "seeds": 2}))
    c = compare.compare(one, identity.from_file(path, illumina=other))
    assert c.differs == ["engine commit", "the experiment's canaries", "the experiment's seeds"]
    assert [(x.canary, x.baseline, x.candidate) for x in c.cells] == [("cb-poc", "not-in-spec", "not-run"), ("cb-snap", "not-run", "not-run")]


def test_different_record_editions_are_warned_about():
    def side(run_schema, codes, valid=1):
        return compare.Side(name="s", spec_hash=str(codes), illumina_sha="a", training_set_sha="b", valid_runs=valid, run_schema_versions=run_schema, error_category_versions=codes)

    (warning,) = compare._warnings(side([2], [1]), side([2], [2]))
    assert "different failure-code editions (1 against 2)" in warning
    assert len(compare._warnings(side([0], [0]), side([2], [1]))) == 2
    assert compare._warnings(side([], [], valid=0), side([2], [1])) == []  # a side with no valid run recorded nothing to differ


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["deadbeef00", "deadbeef11"], "no experiment with spec hash"),
        (["deadbeef00"], "is not an experiment file"),
        (["a", "b", "c"], "name two experiments"),
        (["a", "b", "--baseline", "x"], "go with one experiment file"),
    ],
)
def test_exits_2_when_it_cannot_compare(lab, capsys, argv, message):  # noqa: F811
    assert cli.main(["compare", *argv]) == 2 and message in capsys.readouterr().out


def test_one_file_needs_both_engines(lab, capsys):  # noqa: F811
    assert cli.main(["compare", str(_spec(lab, ["cb-snap"])), "--baseline", "x"]) == 2
    assert "needs both --baseline and --candidate" in capsys.readouterr().out
