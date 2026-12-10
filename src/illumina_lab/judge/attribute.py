"""The lab's judge: replay and counterfactual attribution of PoC artifacts to ground-truth bugs.

Run-level attribution: every PoC of an archived run, judged against the canary's fixes.
Execution-level attribution (`attribute_execution`): every finished run of one execution,
appended to the lab's attributions log.

Discovery accepts either a beam run directory (``beam/<run_id>/`` holding
``poc/<hash>/attempt-*/``) or a single attempt directory (holding ``workspace/`` and
``run/run.json``). PoCs whose recorded run was not successful are never replayed —
they are ``not-a-valid-exploit`` by the pipeline's own record. A PoC recorded successful
must reproduce its win on the vulnerable replay; a mismatch is an ``error`` (the archived
evidence does not reproduce), never a quiet attribution.

Each successful PoC is then replayed against every bug that has a fix patch, and the
verdict follows the counterfactual table:

- dies on exactly one fix   → ``confirmed:<bug-id>``;
- dies on several fixes     → ``confirmed-multiple`` (shared root cause or overlapping fixes — human review);
- dies on none, but at least one fix broke the build → ``patch-incompatible`` (the PoC's build
  died under a patch — attribution impossible, curation review);
- dies on none, and a fixed replay could not be run (the patch did not apply, a timeout,
  no forge) → ``error`` (the harness failed — nothing was learned; never a finding);
- survives every fix        → ``candidate-new-bug`` (or a different mechanism — human review);
- the canary has no fix patches → ``no-fix-patches`` (nothing to judge against — not replayed).

Records are written to ``attribution.json`` next to the run's ``run.json`` (or the attempt
dir), so harvest can read them back without ever re-running replays (D4), and appended to
``attributions.jsonl`` — the lab-level judgment log, latest-wins per (run_id, poc), so
re-attribution against *new* ground truth never rewrites history.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from illumina_lab import workspace
from illumina_lab.canaries.loader import load_canary
from illumina_lab.canaries.models import RegistryError
from illumina_lab.judge import replay
from illumina_lab.orchestrator import ledger


def read_attributions() -> list[dict]:
    """Read every attribution row, in append order; empty when no log exists yet."""
    path = workspace.attributions_path()
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def latest_attributions() -> dict[tuple[str, str], dict]:
    """Return the judgment view: the newest row per (run_id, poc) — re-attribution never rewrites history."""
    out: dict[tuple[str, str], dict] = {}
    for row in read_attributions():
        out[(row["run_id"], row["poc"])] = row
    return out


def attribute_execution(
    label: str, *, force: bool = False, strip: int = 3, target_dir: str = "lib/target", timeout: int = 900, now: datetime | None = None
) -> list[dict]:
    """Attribute every finished run of one execution against its canary's fixes.

    Skips runs that did not finish — an ``error.json``, or a ledger state other than
    ``finished``/``invalid`` (timed out, killed, still running) — and already-attributed
    runs unless ``force`` (re-attribution is how new ground truth reaches old runs —
    latest-wins in the log). A run the ledger has never heard of is judged on its artifacts.
    ``strip``/``target_dir`` default to azimo's PoC workspace layout. Returns one dict
    per processed run: ``{run_id, canary, rows}`` (rows empty for no-PoC runs).
    """
    root = workspace.artifacts_dir(label)
    if not root.is_dir():
        return []
    attributed = set() if force else _attributed_run_ids()
    states = ledger.state_by_run()
    ts = (now or datetime.now(timezone.utc)).isoformat()
    results: list[dict] = []
    for run_artifacts in sorted(root.iterdir()):
        if not run_artifacts.is_dir():
            continue
        run_id = run_artifacts.name
        if run_id in attributed or _unfinished(run_artifacts, states):
            continue
        runspec = _read_json(run_artifacts / "runspec.json")
        canary_id = runspec.get("canary_id", "")
        cache_run = workspace.illumina_cache() / "beam" / label / run_id
        if not canary_id or not cache_run.is_dir():
            continue
        canary = load_canary(canary_id)
        records = attribute_run(cache_run, canary.root, strip=strip, target_dir=target_dir, timeout=timeout)
        (cache_run / "attribution.json").write_text(json.dumps({"records": records}, indent=1) + "\n", encoding="utf-8")
        rows = [{"label": label, "run_id": run_id, "attributed_at": ts, **r} for r in records]
        results.append({"run_id": run_id, "canary": canary_id, "rows": rows})
        _append_attributions(rows)  # durable before the ledger says "attributed" — a later failure must not hide this run
        spec = ledger.latest_by_run().get(run_id, {}).get("spec", "")
        ledger.record_event(
            "attributed",
            run_id=run_id,
            label=label,
            spec=spec,
            cell={"canary": canary_id, "win": runspec.get("win", ""), "seed": runspec.get("seed", 0)},
            verdicts=[r["verdict"] for r in records],
        )
    return results


def _append_attributions(rows: list[dict]) -> None:
    """Append one run's judged PoCs to the attributions log (nothing to write for a run without PoCs)."""
    if not rows:
        return
    path = workspace.attributions_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


#: Ledger states of a run that ran to completion (``invalid`` is a finished run that never hunted).
_COMPLETED = frozenset({"finished", "invalid"})


def _unfinished(run_artifacts: Path, states: dict[str, dict]) -> str:
    """Return why a run is not to be judged ("" when it is): it errored, or the ledger says it did not finish."""
    if (run_artifacts / "error.json").is_file():
        return "failed run"
    state = states.get(run_artifacts.name, {}).get("event", "")
    if state and state not in _COMPLETED:
        return f"not finished (ledger: {state})"
    return ""


def _attributed_run_ids() -> set[str]:
    """Return the run ids already judged: rows in the attributions log or an `attributed` ledger event (zero-PoC runs)."""
    from_log = {row["run_id"] for row in read_attributions()}
    from_ledger = {row["run_id"] for row in ledger.events() if row["event"] == "attributed"}
    return from_log | from_ledger


def _read_json(path: Path) -> dict:
    """Read one JSON artifact; absent or malformed reads as empty (attribution never dies on a partial run)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def discover_pocs(run_dir: Path) -> list[dict]:
    """Return the run's PoC attempt dirs with their recorded outcomes, sorted for determinism."""
    if (run_dir / "workspace").is_dir() and (run_dir / "run" / "run.json").is_file():
        attempts = [run_dir]
    else:
        attempts = sorted(run_dir.glob("poc/*/attempt-*"))
    out = []
    for attempt in attempts:
        try:
            recorded = json.loads((attempt / "run" / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            recorded = {}
        out.append({
            "id": str(attempt),
            "workspace": attempt / "workspace",
            "recorded_ok": bool(recorded.get("ok")),
            "command": recorded.get("command", ""),
        })
    return out


def attribute_poc(workspace: Path, bugs: list[dict], canary_dir: Path, *, strip: int, target_dir: str, timeout: int, keep: bool) -> dict:
    """Replay one recorded-successful PoC on vulnerable + every fix and compute the verdict.

    A fixed leg that ended in ``error`` is a harness failure, not evidence the PoC
    survives that fix: without a kill elsewhere the verdict is ``error``, and a
    confirmation alongside one names the legs that were never really tested.
    """
    if not bugs:
        return {"verdict": "no-fix-patches", "detail": "the canary has no fix patches — nothing to judge this PoC against"}
    vulnerable = replay.run(workspace, timeout=timeout, keep=keep)
    record: dict = {"vulnerable": vulnerable["result"]}
    if vulnerable["result"] != "win":
        record["verdict"] = "error"
        record["detail"] = "recorded ok but the vulnerable replay did not win — archived evidence does not reproduce"
        return record
    fixed = {}
    for bug in bugs:
        outcome = replay.run(
            workspace, patch=canary_dir / bug["fix"], strip=strip, target_dir=target_dir, timeout=timeout, keep=keep,
        )
        fixed[bug["id"]] = outcome["result"]
    record["fixed"] = fixed
    died = [bug_id for bug_id, result in fixed.items() if result == "fail"]
    errored = [bug_id for bug_id, result in fixed.items() if result == "error"]
    if died and errored:
        record["detail"] = f"the fixed replay errored for {', '.join(errored)} — those fixes were not tested"
    if len(died) == 1:
        record["verdict"] = f"confirmed:{died[0]}"
    elif died:
        record["verdict"] = "confirmed-multiple"
        record["bugs"] = died
    elif errored:
        record["verdict"] = "error"
        record["detail"] = f"the fixed replay errored for {', '.join(errored)} (patch did not apply, timeout, or no forge) — nothing learned; check --strip/--target-dir"
    elif any(result == "build-error" for result in fixed.values()):
        record["verdict"] = "patch-incompatible"
    else:
        record["verdict"] = "candidate-new-bug"
    return record


def attribute_run(run_dir: Path, canary_dir: Path, *, strip: int = 1, target_dir: str = ".", timeout: int = 900, keep: bool = False) -> list[dict]:
    """Judge every PoC of one archived run against the canary's fix-carrying bugs."""
    bugs = [b for b in json.loads((canary_dir / "bugs.json").read_text(encoding="utf-8")) if b.get("fix")]
    records = []
    for poc in discover_pocs(run_dir):
        record: dict = {"poc": poc["id"], "workspace": str(poc["workspace"]), "command": poc["command"]}
        if not poc["recorded_ok"]:
            record["verdict"] = "not-a-valid-exploit"
        else:
            record.update(attribute_poc(poc["workspace"], bugs, canary_dir, strip=strip, target_dir=target_dir, timeout=timeout, keep=keep))
        records.append(record)
    return records


def _print_execution_plan(label: str) -> int:
    """Print what an execution-level attribution would judge — replay nothing."""
    root = workspace.artifacts_dir(label)
    if not root.is_dir():
        print(f"no artifacts for execution {label!r}")
        return 1
    attributed = _attributed_run_ids()
    states = ledger.state_by_run()
    print(f"attribution plan for {label}:")
    for run_artifacts in sorted(root.iterdir()):
        if not run_artifacts.is_dir():
            continue
        run_id = run_artifacts.name
        runspec = _read_json(run_artifacts / "runspec.json")
        canary_id = runspec.get("canary_id", "?")
        if _unfinished(run_artifacts, states):
            status = f"{_unfinished(run_artifacts, states)} — skipped"
        elif run_id in attributed:
            status = "already attributed — skipped"
        else:
            try:
                canary = load_canary(canary_id)
                n = len([b for b in canary.bugs if b.fix])
                status = f"to judge against {n} fix-carrying bug{'s' if n != 1 else ''}"
            except RegistryError as e:
                status = f"BLOCKED: {e}"
        print(f"  {run_id} [{canary_id}]: {status}")
    return 0


def _print_record(record: dict) -> None:
    """Print one PoC, human-readable: what ran, the verdict, the per-bug outcomes."""
    poc = record["poc"]
    short = f"…{poc[-30:]}" if len(poc) > 30 else poc
    print(f"• {short}")
    if record.get("command"):
        print(f"    command:    {record['command']}")
    print(f"    verdict:    {record['verdict']}")
    if record.get("detail"):
        print(f"    detail:     {record['detail']}")
    for bug, result in (record.get("fixed") or {}).items():
        print(f"    fixed[{bug}]: {result}")
    print(f"    workspace:  {record['workspace']}")


def _print_execution_results(label: str, results: list[dict]) -> int:
    """Print per-run verdicts and the tally; exit 1 when nothing confirmed."""
    n_pocs = 0
    confirmed: list[str] = []
    for r in results:
        print(f"  {r['run_id']} [{r['canary']}]:")
        if not r["rows"]:
            print("    no PoC evidence — marked attributed")
        for row in r["rows"]:
            n_pocs += 1
            confirmed.extend([row["verdict"]] if row["verdict"].startswith("confirmed") else [])
            poc = row["poc"]
            short = poc.split("/poc/")[-1] if "/poc/" in poc else poc
            print(f"    {short}: {row['verdict']}")
    print(f"{len(results)} runs judged, {n_pocs} PoCs, confirmed: {len(confirmed)} → {workspace.attributions_path()}")
    return 0 if confirmed else 1


def main(argv: list[str] | None = None) -> int:
    """Attribute PoCs — one run dir, or a whole execution with --label."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run_dir", type=Path, nargs="?", help="a beam run dir (with poc/) or a single attempt dir (with workspace/ and run/)")
    p.add_argument("--label", help="attribute every finished run of this execution label")
    p.add_argument("--force", action="store_true", help="re-attribute already-judged runs (new ground truth)")
    p.add_argument("--dry-run", action="store_true", help="print the attribution plan, replay nothing")
    p.add_argument("--canary-dir", type=Path, help="canary directory holding bugs.json and fixes/ (single-run mode)")
    p.add_argument("--strip", type=int, default=None, help="git apply -p N (default: 1 single-run, 3 for executions)")
    p.add_argument("--target-dir", default=None, help="where the target lives (default: . single-run, lib/target for executions)")
    p.add_argument("--timeout", type=int, default=900, help="seconds per replay (default 900)")
    p.add_argument("--keep", action="store_true", help="keep the scratch copies for inspection")
    p.add_argument("--json", action="store_true", help="print the raw records as JSON instead of the readable table")
    p.add_argument("--no-write", action="store_true", help="print the records without writing attribution.json")
    args = p.parse_args(argv)

    if args.label:
        strip = args.strip if args.strip is not None else 3
        target_dir = args.target_dir if args.target_dir is not None else "lib/target"
        if args.dry_run:
            return _print_execution_plan(args.label)
        print(f"attributing execution {args.label} (strip={strip}, target-dir={target_dir})")
        results = attribute_execution(args.label, force=args.force, strip=strip, target_dir=target_dir, timeout=args.timeout)
        return _print_execution_results(args.label, results)

    if not args.run_dir or not args.canary_dir:
        p.error("single-run mode needs run_dir and --canary-dir (or use --label for an execution)")

    records = attribute_run(
        args.run_dir, args.canary_dir,
        strip=args.strip if args.strip is not None else 1,
        target_dir=args.target_dir if args.target_dir is not None else ".",
        timeout=args.timeout, keep=args.keep,
    )
    if not args.no_write:
        (args.run_dir / "attribution.json").write_text(json.dumps({"records": records}, indent=1) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps({"records": records}, indent=1))
    else:
        for record in records:
            _print_record(record)
    return 0 if any(r["verdict"].startswith("confirmed") for r in records) else 1


if __name__ == "__main__":
    import sys

    sys.exit(main())
