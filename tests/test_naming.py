"""Naming tests — spec-hash stability and semantics, label and run-id minting. Offline."""

import hashlib
import json
from datetime import datetime, timezone

import pytest

from illumina_lab import workspace
from illumina_lab.experiment import ExperimentSpec
from illumina_lab.illumina_interface import pin_sha
from illumina_lab.naming import execution_label, run_id, spec_hash

SPEC = ExperimentSpec(name="smoke", canaries=["honk-all-canaries"], wins=["griefing"])
ENGINE = "a" * 40
TS = "b" * 40


def test_spec_hash_stable_across_field_noise():
    # same content, differently-ordered source dict → same hash (canonical dump)
    reordered = ExperimentSpec(**{"wins": ["griefing"], "seeds": 1, "models": {"default": "", "roles": {}},
                                  "canaries": ["honk-all-canaries"], "name": "smoke"})
    assert spec_hash(SPEC, ENGINE, TS) == spec_hash(reordered, ENGINE, TS)
    assert len(spec_hash(SPEC, ENGINE, TS)) == 12


def test_spec_hash_preserves_the_pre_rename_identity():
    now = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)
    assert spec_hash(SPEC, ENGINE, TS) == "a1f0c5260879"
    assert execution_label(SPEC, ENGINE, TS, now=now) == "exp-a1f0c526-smoke-20261103-1"


def test_spec_hash_moves_with_spec_and_pins():
    base = spec_hash(SPEC, ENGINE, TS)
    assert spec_hash(SPEC.model_copy(update={"seeds": 2}), ENGINE, TS) != base  # the spec changed
    assert spec_hash(SPEC, "c" * 40, TS) != base  # the engine moved
    assert spec_hash(SPEC, ENGINE, "d" * 40) != base  # the ground truth moved


def test_label_shape_and_increment():
    now = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)
    label = execution_label(SPEC, ENGINE, TS, now=now)
    stem = f"exp-{spec_hash(SPEC, ENGINE, TS)[:8]}-smoke-20261103"
    assert label == f"{stem}-1"
    assert execution_label(SPEC, ENGINE, TS, now=now, existing=[label]) == f"{stem}-2"


def test_run_id_shape():
    rid = run_id("exp-12345678-smoke-20261103-1", "honk-all-canaries", "griefing", 3)
    assert rid == "exp-12345678-smoke-20261103-1-honk-all-canaries-griefing-s3"


def test_pin_sha_reads_a_repo_head(tmp_path):
    from pathlib import Path

    lab_repo = Path(__file__).resolve().parents[1]
    assert len(pin_sha(lab_repo)) == 40
    with pytest.raises(RuntimeError, match="could not read the pin"):
        pin_sha(tmp_path)  # never a git repo


def test_execution_labels_lists_artifact_dirs(monkeypatch, tmp_path):
    monkeypatch.setenv(workspace.ENV_VAR, str(tmp_path))
    assert workspace.execution_labels() == []
    (tmp_path / "artifacts" / "exp-1").mkdir(parents=True)
    (tmp_path / "artifacts" / "exp-2").mkdir()
    assert workspace.execution_labels() == ["exp-1", "exp-2"]


def test_spec_hash_ignores_list_order():
    a = ExperimentSpec(name="e", canaries=["cb-a", "cb-b"], wins=["w1", "w2"])
    b = ExperimentSpec(name="e", canaries=["cb-b", "cb-a"], wins=["w2", "w1"])
    assert spec_hash(a, "a" * 40, "b" * 40) == spec_hash(b, "a" * 40, "b" * 40)
    c = ExperimentSpec(name="e", canaries=["cb-a"], wins=["w1", "w2"])
    assert spec_hash(a, "a" * 40, "b" * 40) != spec_hash(c, "a" * 40, "b" * 40)


def test_too_long_names_only_the_oversized_ids():
    from illumina_lab.naming import MAX_RUN_ID, too_long

    assert too_long(["a" * MAX_RUN_ID]) == []
    assert too_long(["ok", "b" * (MAX_RUN_ID + 1)]) == [f"{'b' * (MAX_RUN_ID + 1)} ({MAX_RUN_ID + 1} characters)"]


def test_the_run_id_cap_matches_the_pinned_engine():
    # pin-drift tripwire: the cap is the engine's rule, copied; a moved pin must not silently change it
    import re
    from pathlib import Path

    from illumina_lab.naming import MAX_RUN_ID

    store = Path(__file__).resolve().parents[1] / "vendor" / "illumina" / "src" / "illumina" / "core" / "beam" / "store.py"
    if not store.is_file():
        pytest.skip("illumina submodule not initialized")
    m = re.search(r"_SUPPLIED_RUN_ID = re\.compile\(r\"\[A-Za-z0-9\]\[A-Za-z0-9\._-\]\{0,(\d+)\}\"\)", store.read_text())
    assert m, "the engine's run-id rule moved or changed shape — re-read it and update naming.MAX_RUN_ID"
    assert int(m.group(1)) + 1 == MAX_RUN_ID


def test_stop_after_is_identity_only_when_set():
    # D31: a whole-beam spec hashes as it did before the field existed
    content = {**SPEC.model_dump(), "canaries": sorted(SPEC.canaries), "wins": sorted(SPEC.wins)}
    del content["stop_after"]
    blob = json.dumps({"spec": content, "azimo": ENGINE, "training_set": TS}, sort_keys=True, separators=(",", ":"))
    assert spec_hash(SPEC, ENGINE, TS) == hashlib.sha256(blob.encode()).hexdigest()[:12]
    assert spec_hash(SPEC.model_copy(update={"stop_after": "detector"}), ENGINE, TS) != spec_hash(SPEC, ENGINE, TS)
