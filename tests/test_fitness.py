"""Fitness tests — strict recall as a pure function over hand-built inputs. Offline."""

import pytest

from illumina_lab import fitness
from illumina_lab.canaries.models import BugEntry
from illumina_lab.experiment import ExperimentSpec
from illumina_lab.facts import CoverageFacts, FactsRow
from illumina_lab.fitness.strict_recall import strict_recall

SPEC = ExperimentSpec(name="e", canaries=["cb-a"], wins=["w1"], seeds=3)
FIXED = BugEntry(id="b-fixed", files=["A.sol"], win="w1", fix="fixes/b-fixed.patch")
OTHER = BugEntry(id="b-other", files=["B.sol"], win="w1", fix="fixes/b-other.patch")


def _row(seed, *, canary="cb-a", win="w1", valid=True, ok=True):
    coverage = CoverageFacts(scans=1) if valid else CoverageFacts()
    return FactsRow(run_id=f"{canary}-{win}-s{seed}", label="l", canary=canary, win=win, seed=seed, ok=ok, coverage=coverage)


def _score(rows, verdicts=None, bugs=None, spec=SPEC, judged=None):
    judged = frozenset(r.run_id for r in rows) if judged is None else frozenset(judged)
    return strict_recall(fitness.ScoreInput(spec=spec, rows=rows, verdicts=verdicts or {}, judged=judged, bugs={"cb-a": bugs or [FIXED, OTHER]}))


def _by_bug(score):
    return {b.bug: b for b in score.bugs}


def test_caught_and_missed_make_the_fraction():
    rows = [_row(1), _row(2), _row(3)]
    score = _score(rows, {"cb-a-w1-s2": [{"verdict": "confirmed:b-fixed"}], "cb-a-w1-s3": [{"verdict": "confirmed:b-fixed"}, {"verdict": "candidate-new-bug"}]})
    assert (score.numerator, score.denominator, score.value) == (1, 2, 0.5) and score.complete
    caught, missed = _by_bug(score)["b-fixed"], _by_bug(score)["b-other"]
    assert caught.status == "caught" and caught.seeds_caught == [2, 3] and caught.seeds_measured == [1, 2, 3]  # 2 of 3 seeds
    assert missed.status == "missed" and missed.seeds_measured == [1, 2, 3]
    assert score.cells == {"valid": 3, "invalid": 0, "failed": 0, "not-run": 0}


def test_a_bug_without_a_fix_is_not_scoreable_and_never_a_miss():
    score = _score([_row(1), _row(2), _row(3)], bugs=[BugEntry(id="b-nofix", files=["A.sol"], win="w1")])
    assert _by_bug(score)["b-nofix"].status == "not-scoreable"
    assert (score.numerator, score.denominator, score.value) == (0, 0, None)  # nothing to divide by


def test_only_valid_runs_measure_anything():
    rows = [_row(1, valid=False), _row(2, ok=False)]  # one never hunted, one failed, seed 3 never ran
    score = _score(rows, {"cb-a-w1-s1": [{"verdict": "confirmed:b-fixed"}]})  # a verdict on an invalid run is ignored
    assert {b.status for b in score.bugs} == {"not-measured"} and score.value is None and not score.complete
    assert score.cells == {"valid": 0, "invalid": 1, "failed": 1, "not-run": 1}


def test_a_valid_run_never_attributed_does_not_count_as_a_miss():
    score = _score([_row(1), _row(2), _row(3)], judged=["cb-a-w1-s1"])
    assert _by_bug(score)["b-fixed"].status == "missed" and _by_bug(score)["b-fixed"].seeds_measured == [1]
    assert score.unjudged_runs == ["cb-a-w1-s2", "cb-a-w1-s3"] and not score.complete
    assert {b.status for b in _score([_row(1)], judged=[]).bugs} == {"not-measured"}


def test_a_bug_is_measured_by_its_own_win():
    spec = ExperimentSpec(name="e", canaries=["cb-a"], wins=["w1"], seeds=1)
    elsewhere = BugEntry(id="b-elsewhere", files=["A.sol"], win="w2", fix="fixes/x.patch")
    anywhere = BugEntry(id="b-anywhere", files=["A.sol"], fix="fixes/y.patch")  # names no win: any win measures it
    score = _score([_row(1)], bugs=[elsewhere, anywhere], spec=spec)
    assert _by_bug(score)["b-elsewhere"].status == "not-measured" and "not one the experiment runs" in _by_bug(score)["b-elsewhere"].reason
    assert _by_bug(score)["b-anywhere"].status == "missed"
    caught = _score([_row(1)], {"cb-a-w1-s1": [{"verdict": "confirmed:b-elsewhere"}]}, bugs=[elsewhere], spec=spec)
    assert _by_bug(caught)["b-elsewhere"].status == "caught"  # a confirmation counts wherever it came from


def test_confirmed_multiple_is_flagged_not_credited():
    score = _score([_row(1), _row(2), _row(3)], {"cb-a-w1-s1": [{"verdict": "confirmed-multiple", "bugs": ["b-fixed", "b-other"]}]})
    assert score.numerator == 0 and score.denominator == 2
    assert all(b.status == "missed" and "confirmed-multiple" in b.reason for b in score.bugs)


def test_verdicts_of_another_canary_do_not_leak_across():
    spec = ExperimentSpec(name="e", canaries=["cb-a", "cb-z"], wins=["w1"], seeds=1)
    rows = [_row(1), _row(1, canary="cb-z")]
    data = fitness.ScoreInput(
        spec=spec, rows=rows, judged=frozenset(r.run_id for r in rows),
        verdicts={"cb-z-w1-s1": [{"verdict": "confirmed:b-fixed"}]},  # same bug id, other canary's run
        bugs={"cb-a": [FIXED], "cb-z": [FIXED]},
    )
    by = {(b.canary, b.bug): b.status for b in strict_recall(data).bugs}
    assert by == {("cb-a", "b-fixed"): "missed", ("cb-z", "b-fixed"): "caught"}


def test_the_registry_names_its_functions():
    assert "strict-recall" in fitness.names() and fitness.get("strict-recall") is strict_recall
    with pytest.raises(ValueError, match="unknown fitness 'vibes'; known: .*strict-recall"):
        fitness.get("vibes")
    with pytest.raises(ValueError, match="already registered"):
        fitness.register("strict-recall")(strict_recall)
