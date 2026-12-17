"""Experiments as data (D16): the ExperimentSpec — what to run — and the RunSpec — one matrix cell.

An experiment file asserts nothing and scores nothing: it describes the run
matrix (canaries × wins × seeds), the model config and how far each beam runs, and hashes into the
``exp-<sha8>`` identity (``naming.py``). Judgment lives downstream (the judge,
then pluggable fitness over stored outcomes) and never in the spec — changing
the metric must not change the experiment's identity, so there is no fitness
field here (D4).

One matrix cell = one :class:`RunSpec`: self-contained and serializable (D12),
the Runner's currency. It carries the CanaryPointer's binding
(pack/target) and never ground truth (D20).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from illumina_lab.canaries.models import _kebab

#: illumina's model roles (ILLUMINA_MODEL_<ROLE>) — keep in sync with illumina's role tuple (``_ROLES`` in ``core/beam/nodes.py``).
ROLES = ("detect", "decide", "plan", "build", "check", "assess")


#: The stages a beam can be asked to end after: illumina's ``stop_after`` run input (``STOP_AFTER`` in ``core/beam/nodes.py``).
STAGES = ("detector",)


def _stage(v: str) -> str:
    """Require a stage the engine can stop after, or "" for the whole beam."""
    if v and v not in STAGES:
        raise ValueError(f"unknown stop_after {v!r}; known: {', '.join(STAGES)}")
    return v


class ExperimentError(Exception):
    """An experiment file is malformed — fail fast, naming the file."""


class ModelConfig(BaseModel):
    """Which models run the beam's agents: a default plus per-role overrides.

    Maps onto illumina's env resolution (``ILLUMINA_MODEL_<ROLE>`` →
    ``ILLUMINA_MODEL`` → built-in default): the runner stamps env per run, so
    model choice is a first-class experiment variable — an ablation is just
    more matrix cells. Empty ``default`` defers to illumina's default.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    default: str = ""
    roles: dict[str, str] = {}

    @field_validator("roles")
    @classmethod
    def _known_roles(cls, v: dict[str, str]) -> dict[str, str]:
        """Restrict role keys to illumina's role vocabulary."""
        unknown = sorted(set(v) - set(ROLES))
        if unknown:
            raise ValueError(f"unknown model roles {unknown}; known: {', '.join(ROLES)}")
        return v


class ExperimentSpec(BaseModel):
    """The experiment file: the run matrix plus model config. Execution only — no fitness (D4/D16)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    canaries: list[str] = Field(min_length=1)
    wins: list[str] = Field(min_length=1)
    seeds: int = Field(default=1, ge=1)
    models: ModelConfig = ModelConfig()
    stop_after: str = ""  # the last stage every beam runs ("detector"); "" = the whole beam (D31)

    _known_stage = field_validator("stop_after")(_stage)

    @field_validator("name", mode="before")
    @classmethod
    def _name_kebab(cls, v: str) -> str:
        """Require a kebab-case name — it rides the execution label (exp-<sha8>-<name>-<date>-<n>)."""
        return _kebab(v)

    @field_validator("canaries", "wins")
    @classmethod
    def _kebab_lists(cls, v: list[str]) -> list[str]:
        """Require kebab-case, non-repeated canary and win ids — they become run-id components."""
        repeated = sorted({x for x in v if v.count(x) > 1})
        if repeated:
            raise ValueError(f"repeated ids {repeated} — each cell runs once; repeats come from seeds")
        return [_kebab(x) for x in v]


class RunSpec(BaseModel):
    """One matrix cell: the Runner's self-contained currency (D12)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    run_id: str
    label: str
    canary_id: str
    pack: str
    target: str
    win: str
    seed: int = Field(ge=1)
    models: ModelConfig = ModelConfig()
    stop_after: str = ""  # the last stage this beam runs ("detector"); "" = the whole beam (D31)
    illumina_sha: str = Field(default="", validation_alias=AliasChoices("illumina_sha", "azimo_sha"))  # the engine commit this cell must run on ("" = not pinned by the spec's caller)

    _known_stage = field_validator("stop_after")(_stage)

    @property
    def azimo_sha(self) -> str:
        """Return the engine pin through the pre-rename attribute."""
        return self.illumina_sha

    @field_validator("illumina_sha")
    @classmethod
    def _full_sha(cls, v: str) -> str:
        """Require a full 40-hex commit SHA when the engine commit is named."""
        if v and not re.fullmatch(r"[0-9a-f]{40}", v):
            raise ValueError(f"illumina_sha must be a full 40-hex commit SHA, got {v!r}")
        return v


def load_experiment(path: Path) -> ExperimentSpec:
    """Load one experiment file, ExperimentError naming the file on any failure."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ExperimentError(f"no experiment file at {path}") from None
    except json.JSONDecodeError as e:
        raise ExperimentError(f"{path}: malformed JSON: {e}") from e
    try:
        return ExperimentSpec(**data)
    except Exception as e:  # pydantic ValidationError — normalized to the lab's error type
        raise ExperimentError(f"{path}: invalid experiment: {e}") from e
