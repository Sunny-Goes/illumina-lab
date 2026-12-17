"""Live acceptance: `illumina-lab run` on the committed smoke experiment, end to end (D16).

One real honk beam through the whole pipeline — plan, execute, (attribute), harvest —
in a scratch workspace. Asserts run *validity* only: the cell holds a run that actually
hunted. Whether the bug was caught is the metric, read off the summary, never asserted.

Requires ILAB_LIVE_TESTS=1, the illumina venv, a provider key, and network; spends tokens.
Attribution runs only when forge is available.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import require_live

from illumina_lab import illumina_interface, workspace
from illumina_lab.judge import replay
from illumina_lab.orchestrator import run

pytestmark = pytest.mark.live

SPEC = Path(__file__).resolve().parents[1] / "experiments" / "honk-smoke.json"


def test_run_the_smoke_experiment(tmp_path, monkeypatch):
    require_live()
    if not illumina_interface.python().is_file():
        pytest.skip("illumina venv missing — cd vendor/illumina && uv sync")
    monkeypatch.setenv(workspace.ENV_VAR, str(tmp_path))
    report = run.run_experiment(SPEC, attribute_runs=replay.forge_binary() is not None)
    run.print_summary(report)
    assert report.ok, "the smoke cell holds no valid run — see the driver.log named above"
    assert run.run_experiment(SPEC, dry_run=True).planned == []  # a rerun has nothing left to do
