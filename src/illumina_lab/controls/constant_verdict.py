"""The R2 control: no deterministic step gave one verdict for every route (D29).

R2 reads "every verdict a step can give is reachable in practice; a step that gives
the same answer on every route is broken". The control pools the routes of every valid
run of the experiment and, for each step whose verdict a route outcome records, counts
the verdicts it gave:

- two or more different verdicts: the step ``pass``es;
- one verdict only, over at least :data:`MIN_ROUTES` routes: it ``fail``s;
- one verdict only over fewer routes, or none recorded: ``no-data``.

The rule is applied to every step alike. A step can give one verdict for an innocent
reason (nothing needed repair, nothing had been refuted before); the control reports
that as a fail all the same, because telling the two apart is the diagnosis a fail asks
for, not something to build into the check. A fail is a reason to look at the step, not
proof that it is broken.
"""

from __future__ import annotations

from typing import Any

from illumina_lab import controls, validity

NAME = "constant-verdict"
REQUIREMENT = "R2"

#: Fewer routes than this cannot make a step fail: a short run is not a constant verdict.
MIN_ROUTES = 3

#: The steps a route outcome records a verdict for, and the facts field each is recorded in.
STEPS = (
    ("path validation", "path_validated"),
    ("grounding", "grounding_status"),
    ("repair", "repair_outcome"),
    ("suppression", "suppressed"),
    ("emission", "emission"),
)


@controls.register(NAME)
def constant_verdict(data: controls.ControlInput) -> controls.ControlResult:
    """Answer R2 for one experiment: per step, the verdicts given over the routes of its valid runs."""
    valid = [row for row in data.rows if validity.status_of(row) == "valid"]
    routes = [route for row in valid for route in row.routes]
    steps = [_step(step, field, [getattr(route, field) for route in routes]) for step, field in STEPS]
    answers = {s.answer for s in steps}
    return controls.ControlResult(
        control=NAME,
        requirement=REQUIREMENT,
        answer="fail" if "fail" in answers else "no-data" if "no-data" in answers else "pass",
        runs=len(data.rows),
        valid_runs=len(valid),
        routes=len(routes),
        minimum_routes=MIN_ROUTES,
        steps=steps,
    )


def _step(step: str, field: str, values: list[Any]) -> controls.StepResult:
    counts: dict[str, int] = {}
    for value in values:
        label = _label(value)
        if label:
            counts[label] = counts.get(label, 0) + 1
    recorded = sum(counts.values())
    answer = "pass" if len(counts) > 1 else "fail" if recorded >= MIN_ROUTES else "no-data"
    return controls.StepResult(step=step, field=field, answer=answer, routes=recorded, verdicts=dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))))


def _label(value: Any) -> str:
    """Name a recorded verdict; "" when the engine recorded none (never a verdict of its own)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value if isinstance(value, str) else ""
