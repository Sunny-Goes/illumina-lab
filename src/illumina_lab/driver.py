"""The beam driver — one RunSpec in, one beam run, the state on disk.

Runs as ``<illumina venv python> -m illumina_lab.driver <runspec.json>`` — the
LocalRunner spawns exactly that: illumina's interpreter, the lab's code via
PYTHONPATH (D9). The driver stamps the run's env *before* importing illumina
(the engine reads env at import time), drives illumina's own entry point —
``illumina.cli.run_graph`` with our run_id (illumina PR #174) — and dumps the
final state to ``artifacts/<label>/<run_id>/state.json``. A failure writes
``error.json`` (traceback included) and exits 1; the ledger's failed/finished
comes from the exit code. API keys arrive via the inherited environment — the
driver never touches a key file. A RunSpec with ``stop_after`` ends the beam
after that stage (D31).
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class RunProvenance(BaseModel):
    """What the driver records at spawn — the pins that produced this run (D10)."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    run_id: str
    label: str
    illumina_sha: str = Field(validation_alias=AliasChoices("illumina_sha", "azimo_sha"))
    training_set_sha: str
    started_at: str

    @property
    def azimo_sha(self) -> str:
        """Return the engine pin through the pre-rename attribute."""
        return self.illumina_sha


def _provenance(spec: Any) -> RunProvenance:
    """Stamp the run's provenance: both pins plus when it started."""
    from illumina_lab import illumina_interface
    from illumina_lab.canaries.loader import store_root

    return RunProvenance(
        run_id=spec.run_id,
        label=spec.label,
        illumina_sha=illumina_interface.pin_sha(illumina_interface.root()),
        training_set_sha=illumina_interface.pin_sha(store_root()),
        started_at=datetime.now(timezone.utc).isoformat(),
    )


def stamp_env(spec: Any) -> dict[str, str]:
    """Return the env mapping for one run — applied before illumina is imported.

    The store and the cache point into the workspace/engine checkout the lab
    controls; the label nests illumina's evidence under ``beam/<label>/``; the
    pack's target and the per-role models are the RunSpec's binding (D12).
    """
    from illumina_lab import illumina_interface, workspace

    env = {
        "ILLUMINA_STORE": str(illumina_interface.store()),
        "ILLUMINA_CACHE": str(workspace.illumina_cache()),
        "ILLUMINA_RUN_LABEL": spec.label,
        f"ILLUMINA_{spec.pack.upper()}_TARGET": spec.target,
        "LANGSMITH_PROJECT": spec.label,
    }
    if spec.models.default:
        env["ILLUMINA_MODEL"] = spec.models.default
    for role, model in spec.models.roles.items():
        env[f"ILLUMINA_MODEL_{role.upper()}"] = model
    return env


def apply_env(spec: Any) -> None:
    """Make the process env the run's: drop inherited model choices, then stamp the RunSpec's.

    The engine resolves ``ILLUMINA_MODEL_<ROLE>`` then ``ILLUMINA_MODEL`` from the
    environment, and the runner passes the operator's shell through. A model variable
    left over from an earlier session would silently choose the model of a spec that
    names none, under the spec hash that means "engine default" — so the spec is the
    only source: what it does not set is unset.
    """
    for name in [k for k in os.environ if k == "ILLUMINA_MODEL" or k.startswith("ILLUMINA_MODEL_")]:
        del os.environ[name]
    os.environ.update(stamp_env(spec))


def _stage_input(spec: Any, run_graph: Any) -> dict[str, str]:
    """Return the ``stop_after`` argument for the engine's entry point; nothing for a whole beam (D31).

    An engine from before the argument existed would run the whole beam under a spec
    that says otherwise, so it is refused here, before the beam starts.
    """
    import inspect

    if not spec.stop_after:
        return {}
    if "stop_after" not in inspect.signature(run_graph).parameters:
        raise RuntimeError(f"this engine cannot stop a beam after the {spec.stop_after}: its run_graph takes no stop_after")
    return {"stop_after": spec.stop_after}


def _default(o: Any) -> Any:
    """Serialize the final state's leaves: pydantic models, dataclasses, Paths, sets; else str."""
    from pydantic import BaseModel

    if isinstance(o, BaseModel):
        return o.model_dump(mode="json")
    if is_dataclass(o) and not isinstance(o, type):
        return asdict(o)
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, (set, frozenset)):
        return sorted(str(x) for x in o)
    return str(o)


def main(argv: list[str]) -> int:
    """Run one RunSpec's beam; 0 with state.json written, 1 with error.json."""
    from illumina_lab import workspace
    from illumina_lab.experiment import RunSpec

    spec_path = Path(argv[0])
    spec = RunSpec(**json.loads(spec_path.read_text(encoding="utf-8")))

    apply_env(spec)  # before any illumina import — the engine reads env at import time

    run = workspace.run_dir(spec.label, spec.run_id)
    run.mkdir(parents=True, exist_ok=True)
    (run / "runspec.json").write_text(spec_path.read_text(encoding="utf-8"))  # the exact bytes received
    provenance = _provenance(spec)
    (run / "provenance.json").write_text(provenance.model_dump_json(indent=1) + "\n", encoding="utf-8")
    print(f"driver: {spec.run_id} — beam {spec.pack}:{spec.win} target {spec.target}", flush=True)
    try:
        if spec.illumina_sha and provenance.illumina_sha != spec.illumina_sha:
            raise RuntimeError(f"engine mismatch: this cell is pinned to illumina {spec.illumina_sha[:12]}, the engine checkout is at {provenance.illumina_sha[:12]}")
        from illumina.cli import run_graph

        _, state = run_graph(spec.pack, thread_id=spec.run_id, win=spec.win, run_id=spec.run_id, **_stage_input(spec, run_graph))
        (run / "state.json").write_text(json.dumps(state, default=_default, indent=1) + "\n", encoding="utf-8")
    except Exception:
        (run / "error.json").write_text(json.dumps({"traceback": traceback.format_exc()}, indent=1) + "\n", encoding="utf-8")
        print(f"driver: {spec.run_id} failed — see error.json", flush=True)
        return 1
    print(f"driver: {spec.run_id} finished — {len(state.get('findings', []))} findings", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
