"""Controls and `illumina-lab health` — a requirement judged on recorded runs. Offline, fake driver."""

import json

import pytest
from test_run import _go, _spec, lab  # noqa: F401 — the synthetic lab fixture and its helpers

from illumina_lab import cli, controls, facts, health, identity, workspace
from illumina_lab.controls import constant_verdict as r2
from illumina_lab.experiment import ExperimentSpec
from illumina_lab.facts import CoverageFacts, FactsRow, RouteFacts

SPEC = ExperimentSpec(name="smoke", canaries=["cb-snap"], wins=["griefing"])
HUNTED = CoverageFacts(scans=1)


def _route(grounding="grounded_candidate", validated=True, repair="not_needed", emission="forwarded_to_decider", suppressed=None) -> RouteFacts:
    return RouteFacts(file="A.sol", function="f()", path_validated=validated, grounding_status=grounding, repair_outcome=repair, emission=emission, suppressed=suppressed)


def _row(routes, n=1, **kw) -> FactsRow:
    return FactsRow(run_id=f"run-{n}", label="l", spec="s", ok=True, coverage=HUNTED, routes=routes, **kw)


def _answer(rows) -> tuple[str, dict[str, str]]:
    result = r2.constant_verdict(controls.ControlInput(spec=SPEC, rows=rows))
    return result.answer, {s.step: s.answer for s in result.steps}


def test_r2_fails_on_a_step_that_gave_one_verdict_for_every_route():
    # the control seen to fail (on fabricated facts): grounding answers `unknown` whatever the route
    routes = [_route("unknown", False, repair, "not_forwarded") for repair in ("exhausted", "no_progress", "exhausted", "not_needed")]
    answer, steps = _answer([_row(routes[:2], 1), _row(routes[2:], 2)])
    assert answer == "fail"
    assert steps == {"path validation": "fail", "grounding": "fail", "repair": "pass", "suppression": "no-data", "emission": "fail"}
    result = r2.constant_verdict(controls.ControlInput(spec=SPEC, rows=[_row(routes)]))
    grounding = next(s for s in result.steps if s.step == "grounding")
    assert (grounding.field, grounding.routes, grounding.verdicts) == ("grounding_status", 4, {"unknown": 4})
    assert (result.requirement, result.routes, result.valid_runs, result.minimum_routes) == ("R2", 4, 1, 3)


def test_r2_passes_when_every_step_gave_more_than_one_verdict():
    routes = [
        _route("grounded_candidate", True, "not_needed", "forwarded_to_decider", False),
        _route("unknown", False, "exhausted", "not_forwarded", False),
        _route("unreachable", False, "succeeded", "suppressed_duplicate", True),
    ]
    answer, steps = _answer([_row(routes)])
    assert answer == "pass" and set(steps.values()) == {"pass"}


def test_r2_needs_the_minimum_before_one_verdict_is_a_fail():
    same = [_route("unknown", False, "exhausted", "not_forwarded", False)] * 2
    assert _answer([_row(same)])[0] == "no-data"  # two routes agreeing is a short run, not a constant verdict
    assert _answer([_row(same * 2)])[0] == "fail"
    assert _answer([_row([])])[0] == "no-data" and _answer([])[0] == "no-data"


def test_r2_two_verdicts_pass_below_the_minimum():
    # the minimum guards the claim "constant"; two different verdicts already disprove it
    answer, steps = _answer([_row([_route("unknown", False), _route("grounded_candidate", True)])])
    assert steps["grounding"] == "pass" and steps["path validation"] == "pass" and answer == "no-data"


def test_r2_applies_the_rule_to_every_step_alike():
    # nothing needed repair in any route: reported as a fail all the same (D29: no exceptions in the check)
    routes = [_route("grounded_candidate", True), _route("unknown", False), _route("unreachable", False, emission="not_forwarded")]
    answer, steps = _answer([_row(routes)])
    assert steps["repair"] == "fail" and answer == "fail"


def test_r2_reads_only_valid_runs_and_never_counts_an_unrecorded_verdict():
    constant = [_route("unknown", False, "exhausted", "not_forwarded")] * 5
    failed = FactsRow(run_id="f", label="l", spec="s", ok=False, coverage=HUNTED, routes=constant)
    errored = FactsRow(run_id="e", label="l", spec="s", ok=True, coverage=CoverageFacts(scans=1, errored="429"), routes=constant)
    never = FactsRow(run_id="n", label="l", spec="s", ok=True, routes=constant)
    result = r2.constant_verdict(controls.ControlInput(spec=SPEC, rows=[failed, errored, never, _row([RouteFacts(file="A.sol")] * 5)]))
    assert (result.answer, result.runs, result.valid_runs, result.routes) == ("no-data", 4, 1, 5)
    assert all(s.routes == 0 and s.verdicts == {} for s in result.steps)  # a bare route recorded no verdict at all


def test_the_registry_knows_the_control():
    assert controls.names() == ["constant-verdict"] and controls.get("constant-verdict") is r2.constant_verdict
    with pytest.raises(ValueError, match="unknown control 'nope'; known: constant-verdict"):
        controls.get("nope")
    with pytest.raises(ValueError, match="already registered"):
        controls.register("constant-verdict")(r2.constant_verdict)


def _give_routes(label: str, routes: list[dict]) -> None:
    """Rewrite each recorded run's state so it holds these routes, then derive the facts again."""
    for run in workspace.artifacts_dir(label).iterdir():
        if run.is_dir():
            state = json.loads((run / "state.json").read_text())
            state["detector_output"]["routes"] = routes
            (run / "state.json").write_text(json.dumps(state))
    facts.rebuild()


STUCK = {"bug_site": {"file": "A.sol", "function_signature": "f()"}, "path_validated": False, "grounding_status": "unknown", "repair_outcome": "exhausted", "emission": "not_forwarded"}


def test_health_reports_an_experiment_from_its_recorded_runs(lab, capsys):  # noqa: F811
    path = _spec(lab, ["cb-snap"], seeds=2)
    report, _ = _go(path)
    experiment = identity.from_file(path)
    assert health.report(experiment)[0].answer == "no-data"  # the runs proposed no route

    _give_routes(report.label, [STUCK, {**STUCK, "repair_outcome": "no_progress"}])
    (result,) = health.report(experiment)
    assert (result.answer, result.valid_runs, result.routes) == ("fail", 2, 4)
    assert health.report(identity.from_hash(report.spec_hash[:8])) == [result]  # the hash names the same experiment

    assert cli.main(["health", str(path)]) == 0  # a failing control is a report, not an error
    out = capsys.readouterr().out
    assert "R2 constant-verdict: FAIL   4 route(s) in 2 valid run(s) of 2" in out
    assert "  grounding        FAIL     unknown 4" in out and "  repair           pass     exhausted 2, no_progress 2" in out
    assert "  suppression      no data  no route recorded a verdict" in out and "needs 3 route(s) or more to fail" in out


def test_health_json_and_the_control_filter(lab, capsys):  # noqa: F811
    path = _spec(lab, ["cb-snap"])
    _go(path)
    capsys.readouterr()
    assert cli.main(["health", str(path), "--json", "--control", "constant-verdict"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["experiment"] == "smoke" and [c["requirement"] for c in payload["controls"]] == ["R2"]
    assert [s["field"] for s in payload["controls"][0]["steps"]] == ["path_validated", "grounding_status", "repair_outcome", "suppressed", "emission"]


def test_health_exits_2_when_it_cannot_report(lab, capsys):  # noqa: F811
    path = _spec(lab, ["cb-snap"])
    assert cli.main(["health", "deadbeef00"]) == 2 and "no experiment with spec hash" in capsys.readouterr().out
    assert cli.main(["health", str(path), "--control", "nope"]) == 2 and "unknown control 'nope'" in capsys.readouterr().out
    assert cli.main(["health", "deadbeef00", "--illumina", "main"]) == 2 and "go with an experiment file" in capsys.readouterr().out


def test_an_experiment_never_run_reports_no_data(lab, capsys):  # noqa: F811
    assert cli.main(["health", str(_spec(lab, ["cb-snap"]))]) == 0
    assert "R2 constant-verdict: no data   0 route(s) in 0 valid run(s) of 0" in capsys.readouterr().out
