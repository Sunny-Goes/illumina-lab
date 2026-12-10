"""Strict recall — of the bugs the lab can judge, how many did the engine catch? (D22, D27).

    recall = caught / (caught + missed)

Every ground-truth bug of the experiment's canaries lands in exactly one state:

- **caught** — a valid run holds a PoC attributed ``confirmed:<bug>``: it wins on the
  vulnerable snapshot and dies with this bug's fix applied. Any cell, any seed — a
  confirmation is a confirmation wherever it came from.
- **missed** — the bug was measured (below) and nothing confirmed it.
- **not-measured** — no valid, judged run exists in the bug's cell(s), so the experiment
  says nothing about it: the cell failed, was invalid, was never attributed, or the
  bug's win condition is not one the experiment runs. Never counted as a miss.
- **not-scoreable** — the bug has no fix patch, so the counterfactual judge cannot tell
  whether a PoC is about it.

A bug's cells are its canary × its ``win`` (a beam hunts one win; a bug that names none
is measured by any win) × every seed. "Strict" is the bar: only a single-bug
confirmation counts. ``confirmed-multiple`` — the PoC dies under several fixes — is
flagged on the bug as needing review, not credited.

Seeds are repetitions: caught means caught in at least one, and the per-seed counts ride
along so noise stays visible.
"""

from __future__ import annotations

from illumina_lab.fitness import BugOutcome, Score, ScoreInput, register
from illumina_lab.validity import STATUSES, status_of

NAME = "strict-recall"


@register(NAME)
def strict_recall(data: ScoreInput) -> Score:
    """Score one experiment: caught / (caught + missed) over its fix-carrying, measured bugs."""
    spec = data.spec
    seeds = range(1, spec.seeds + 1)
    best: dict[tuple[str, str, int], str] = {}  # cell → best status among its runs
    measured: dict[tuple[str, str, int], list[str]] = {}  # cell → its valid, judged run ids
    unjudged: list[str] = []
    for row in data.rows:
        cell = (row.canary, row.win, row.seed)
        status = status_of(row)
        if cell not in best or STATUSES.index(status) < STATUSES.index(best[cell]):
            best[cell] = status
        if status == "valid":
            if row.run_id in data.judged or row.run_id in data.verdicts:
                measured.setdefault(cell, []).append(row.run_id)
            else:
                unjudged.append(row.run_id)

    matrix = [(c, w, s) for c in sorted(spec.canaries) for w in sorted(spec.wins) for s in seeds]
    cells = {status: sum(best.get(cell, "not-run") == status for cell in matrix) for status in STATUSES}
    valid_runs = {row.run_id: row for row in data.rows if status_of(row) == "valid"}

    outcomes: list[BugOutcome] = []
    for canary in sorted(spec.canaries):
        for bug in data.bugs.get(canary, []):
            base = {"canary": canary, "bug": bug.id, "win": bug.win}
            if not bug.fix:
                outcomes.append(BugOutcome(**base, status="not-scoreable", reason="no fix patch"))
                continue
            caught, ambiguous = set(), set()
            for run_id, row in valid_runs.items():
                if row.canary != canary:
                    continue
                for record in data.verdicts.get(run_id, []):
                    if record.get("verdict") == f"confirmed:{bug.id}":
                        caught.add(row.seed)
                    elif record.get("verdict") == "confirmed-multiple" and bug.id in (record.get("bugs") or []):
                        ambiguous.add(row.seed)
            wins = [bug.win] if bug.win else sorted(spec.wins)
            in_experiment = [w for w in wins if w in spec.wins]
            measured_seeds = sorted({s for w in in_experiment for s in seeds if measured.get((canary, w, s))})
            if caught:
                outcomes.append(BugOutcome(**base, status="caught", seeds_caught=sorted(caught), seeds_measured=sorted(set(measured_seeds) | caught)))
            elif not in_experiment:
                outcomes.append(BugOutcome(**base, status="not-measured", reason=f"its win {bug.win!r} is not one the experiment runs"))
            elif not measured_seeds:
                outcomes.append(BugOutcome(**base, status="not-measured", reason="its cell has no valid, attributed run"))
            else:
                note = f"a PoC dies under several fixes including this one (confirmed-multiple, seed {', '.join(map(str, sorted(ambiguous)))}) — review" if ambiguous else ""
                outcomes.append(BugOutcome(**base, status="missed", seeds_measured=measured_seeds, reason=note))

    numerator = sum(o.status == "caught" for o in outcomes)
    denominator = numerator + sum(o.status == "missed" for o in outcomes)
    return Score(
        fitness=NAME,
        value=numerator / denominator if denominator else None,
        numerator=numerator,
        denominator=denominator,
        complete=all(measured.get(cell) for cell in matrix),
        cells=cells,
        unjudged_runs=sorted(unjudged),
        bugs=outcomes,
    )
