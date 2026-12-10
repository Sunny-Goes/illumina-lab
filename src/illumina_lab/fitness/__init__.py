"""Fitness — pure, pluggable scores over what the lab already recorded (D4, D27).

A fitness function turns one experiment's stored results into a :class:`Score`. It is a
pure function of its :class:`ScoreInput` — facts rows, the current attribution verdicts,
the canaries' bug lists — and reads no file, runs no beam and replays nothing, so adding a
metric never requires re-running an experiment and a score can always be recomputed. Fitness is
not part of an experiment's identity: it is chosen when results are read, not when runs
are made.

Functions register by name; ``strict-recall`` is the first.
"""

from __future__ import annotations

from typing import Callable

from pydantic import BaseModel, ConfigDict

from illumina_lab.canaries.models import BugEntry
from illumina_lab.experiment import ExperimentSpec
from illumina_lab.facts import FactsRow

#: What a bug's row in a score can say.
BUG_STATUSES = ("caught", "missed", "not-measured", "not-scoreable")


class ScoreInput(BaseModel):
    """Everything a fitness function may look at for one experiment."""

    model_config = ConfigDict(frozen=True)

    spec: ExperimentSpec
    rows: list[FactsRow]  # every harvested run of the experiment, valid or not
    verdicts: dict[str, list[dict]] = {}  # run_id → its PoCs' current attribution rows (latest per PoC)
    judged: frozenset[str] = frozenset()  # run ids attribution has processed (a run without PoCs included)
    bugs: dict[str, list[BugEntry]] = {}  # canary id → its ground-truth bugs


class BugOutcome(BaseModel):
    """One ground-truth bug's row in a score."""

    model_config = ConfigDict(frozen=True)

    canary: str
    bug: str
    win: str = ""
    status: str  # one of BUG_STATUSES
    seeds_caught: list[int] = []
    seeds_measured: list[int] = []  # seeds with a valid, judged run in the bug's cell(s)
    reason: str = ""  # why not-measured / not-scoreable, or a caveat on a miss


class Score(BaseModel):
    """One fitness function's result over one experiment."""

    model_config = ConfigDict(frozen=True)

    fitness: str
    value: float | None = None  # None when there is nothing to divide by
    numerator: int = 0
    denominator: int = 0
    complete: bool = False  # every cell of the matrix holds a valid, judged run
    cells: dict[str, int] = {}  # status → count over the matrix (valid / invalid / failed / not-run)
    unjudged_runs: list[str] = []  # valid runs attribution never processed
    bugs: list[BugOutcome] = []


Fitness = Callable[[ScoreInput], Score]

_REGISTRY: dict[str, Fitness] = {}


def register(name: str) -> Callable[[Fitness], Fitness]:
    """Register a fitness function under a kebab-case name."""

    def add(fn: Fitness) -> Fitness:
        if name in _REGISTRY:
            raise ValueError(f"fitness {name!r} is already registered")
        _REGISTRY[name] = fn
        return fn

    return add


def names() -> list[str]:
    """Return the registered fitness names."""
    return sorted(_REGISTRY)


def get(name: str) -> Fitness:
    """Return a registered fitness function; ValueError naming the known ones otherwise."""
    if name not in _REGISTRY:
        raise ValueError(f"unknown fitness {name!r}; known: {', '.join(names())}")
    return _REGISTRY[name]


from illumina_lab.fitness import strict_recall  # noqa: E402, F401 — registers itself
