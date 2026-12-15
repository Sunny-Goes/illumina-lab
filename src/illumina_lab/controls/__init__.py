"""Controls — did a stated requirement hold in an experiment's recorded runs (D29).

A control is the third way the lab reads an experiment, beside validity (did a run
measure anything) and fitness (how many known bugs were caught). It judges one
requirement the engine is meant to meet, named by its id in the engine's
``agents/requirements.md``, and answers ``pass``, ``fail`` or ``no-data``. It says
nothing about bugs caught: a repair can turn a control from fail to pass and leave
recall where it was.

Like a fitness function, a control is a pure function of its :class:`ControlInput`. It
reads no file and runs nothing, so it can be asked again at any time and a new control
never requires re-running an experiment. Controls register by name; ``constant-verdict``
(R2) is the first.
"""

from __future__ import annotations

from typing import Callable

from pydantic import BaseModel, ConfigDict

from illumina_lab.experiment import ExperimentSpec
from illumina_lab.facts import FactsRow

#: What a control, or one of its parts, can answer. ``no-data`` is not a pass.
ANSWERS = ("pass", "fail", "no-data")


class ControlInput(BaseModel):
    """Everything a control may look at for one experiment."""

    model_config = ConfigDict(frozen=True)

    spec: ExperimentSpec
    rows: list[FactsRow]  # every harvested run of the experiment, valid or not


class StepResult(BaseModel):
    """One deterministic step's part of a control's answer."""

    model_config = ConfigDict(frozen=True)

    step: str
    field: str  # the route-outcome field the step's verdict is recorded in
    answer: str  # one of ANSWERS
    routes: int = 0  # routes that recorded a verdict for this step
    verdicts: dict[str, int] = {}  # verdict → how many routes got it


class ControlResult(BaseModel):
    """One control's answer over one experiment, with the counts behind it."""

    model_config = ConfigDict(frozen=True)

    control: str
    requirement: str  # the requirement's id in the engine's agents/requirements.md
    answer: str  # one of ANSWERS
    runs: int = 0  # harvested runs of the experiment
    valid_runs: int = 0  # the ones the control read
    routes: int = 0  # routes in the valid runs
    minimum_routes: int = 0  # fewer routes than this cannot make a step fail
    steps: list[StepResult] = []


Control = Callable[[ControlInput], ControlResult]

_REGISTRY: dict[str, Control] = {}


def register(name: str) -> Callable[[Control], Control]:
    """Register a control under a kebab-case name."""

    def add(fn: Control) -> Control:
        if name in _REGISTRY:
            raise ValueError(f"control {name!r} is already registered")
        _REGISTRY[name] = fn
        return fn

    return add


def names() -> list[str]:
    """Return the registered control names."""
    return sorted(_REGISTRY)


def get(name: str) -> Control:
    """Return a registered control; ValueError naming the known ones otherwise."""
    if name not in _REGISTRY:
        raise ValueError(f"unknown control {name!r}; known: {', '.join(names())}")
    return _REGISTRY[name]


from illumina_lab.controls import constant_verdict  # noqa: E402, F401 — registers itself
