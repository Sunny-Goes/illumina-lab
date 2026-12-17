"""A fake driver for runner tests — reads the runspec, writes state.json, fails/sleeps on demand.

Spawned as ``python -m fake_driver <runspec.json>`` by LocalRunner under test: no lab
imports, stdlib only — it proves the runner's machinery (env, logs, exit codes) without
touching illumina. "fail"/"slow" in the run_id trigger the failure/timeout paths ("doze"
sleeps two seconds and succeeds); when
FAKE_DRIVER_MARKERS names a file, start/end lines append there (the concurrency-cap test).

A successful run dumps a state with one ``llm_scan`` coverage record (a valid run) and
leaves the engine's evidence folder behind, like a real beam. "invalid" in the run_id
dumps a state with no coverage (the hunt never happened); "flaky" does so only the first
time, tracked by the file FAKE_DRIVER_FLAKY names; "errored" dumps a scan record that
died (what a real beam leaves when the provider call fails); "poc" leaves one recorded-successful
PoC attempt in the evidence folder.
"""

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    spec = json.loads(Path(sys.argv[1]).read_text())
    run = Path(os.environ["ILAB_WORKSPACE"]) / "artifacts" / spec["label"] / spec["run_id"]
    run.mkdir(parents=True, exist_ok=True)
    markers = os.environ.get("FAKE_DRIVER_MARKERS")
    if markers:
        with open(markers, "a") as f:
            f.write(f"start {spec['run_id']}\n")
    if "fail" in spec["run_id"]:
        (run / "error.json").write_text("{}")
        return 1
    if "slow" in spec["run_id"]:
        time.sleep(30)
    if "doze" in spec["run_id"]:
        time.sleep(2)
    time.sleep(0.05)
    never_hunted = "invalid" in spec["run_id"]
    flaky = os.environ.get("FAKE_DRIVER_FLAKY")
    if "flaky" in spec["run_id"] and flaky and not Path(flaky).exists():
        Path(flaky).write_text("seen")
        never_hunted = True
    scan = {"kind": "llm_scan", "detector": spec["win"], "files_read": ["A.sol"], "tool_calls": {"read_file": 1}, "llm_calls": 2}
    if "errored" in spec["run_id"]:
        scan = {**scan, "files_read": [], "errored": "RuntimeError: AnthropicConnectionError: Connection error."}
    state = {"findings": [], "detector_output": {"coverage": [] if never_hunted else [scan]}}
    (run / "state.json").write_text(json.dumps(state))
    evidence = Path(os.environ["ILAB_WORKSPACE"]) / "illumina-cache" / "beam" / spec["label"] / spec["run_id"]
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "run.json").write_text(json.dumps({"run_id": spec["run_id"], "models": {"detect": "fake:model"}}))
    if "poc" in spec["run_id"]:
        attempt = evidence / "poc" / "abc123" / "attempt-1"
        (attempt / "workspace").mkdir(parents=True)
        (attempt / "run").mkdir()
        (attempt / "run" / "run.json").write_text(json.dumps({"ok": True, "command": "forge test"}))
    sys.stdout.write(f"fake driver ran {spec['run_id']}\n")
    if markers:
        with open(markers, "a") as f:
            f.write(f"end {spec['run_id']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
