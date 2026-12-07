# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

illumina-lab is the evaluation harness for **illumina** (repo `Sunny-Goes/azimo`, Python package `illumina`), a smart-contract auditing engine. The lab runs illumina "beams" against **canaries** (codebases pinned at a commit with known, documented bugs), harvests each run into **facts**, and judges which planted bugs a run actually caught. The engine under test and the ground truth both live in pinned git submodules under `vendor/`; this repo holds only the glue.

Vocabulary used everywhere in code and docs: canary, beam (one pack × one win condition), run matrix (canary × win × seed), facts, fitness, folds. Decisions are numbered **D1–D24** in `docs/decisions.md` and cited by number in docstrings; read the relevant D-entry before changing behavior it governs.

## Commands

```bash
# one-time setup
git submodule update --init          # vendor/azimo + vendor/illumina-training-set (or clone with --recurse-submodules)
uv sync                              # the lab's venv (.venv) — code + pytest + ruff
cd vendor/azimo && uv sync           # the ENGINE's venv (vendor/azimo/.venv) — only needed for live beams and the smoke test

# tests (offline by default; live tests skip unless ILAB_LIVE_TESTS=1)
uv run pytest
uv run pytest tests/test_runner.py::test_failed_run        # one test
uv run pytest -k counterfactual                            # by keyword

# live tests — opt-in, each gated by ILAB_LIVE_TESTS=1
ILAB_LIVE_TESTS=1 uv run pytest tests/test_beam_live.py     # one real honk beam: needs azimo venv + provider key (e.g. ANTHROPIC_API_KEY) + network; spends tokens
ILAB_LIVE_TESTS=1 uv run pytest tests/test_certify_live.py  # training-set ci/certify.sh against this lab's judge: needs forge + network; no tokens

# lint (ruff only; no formatter is configured)
uv run ruff check .

# the console script
uv run illumina-lab replay <workspace> [--patch P --strip 3 --target-dir lib/target]
uv run illumina-lab counterfactual <workspace> --canary-dir <dir> --bug <id> --strip 3 --target-dir lib/target
uv run illumina-lab attribute <beam-run-dir> --canary-dir <dir> --strip 3 --target-dir lib/target [--no-write] [--json]   # single run
uv run illumina-lab attribute --label <execution-label> [--dry-run] [--force]                                              # whole execution
uv run illumina-lab certify <canary-id>                                                                                    # pre-beam ground-truth gate (needs forge)
```

Each subcommand owns its argparse (`illumina-lab <sub> --help`). Things the help text won't make obvious:

- `--strip` / `--target-dir` default to `1` / `.` for `replay`, `counterfactual` and single-run `attribute`, but azimo PoC workspaces materialize the target at `lib/target` rooted at a subtree, so real workspaces need `--strip 3 --target-dir lib/target`. `attribute --label` already defaults to those values.
- `attribute --label` skips failed runs and runs already judged; `--force` re-attributes (how new fix patches reach old runs); `--dry-run` prints the plan and replays nothing.
- Single-run `attribute` exits 1 unless at least one verdict is `confirmed*`, so a non-zero exit is not necessarily a harness failure.
- `certify` shells to the store's `ci/certify.sh` with `LAB_CMD` pointed back at this CLI: every bug with a fix and a reference PoC must win on the vulnerable snapshot and die on the fixed one.

Without the submodules initialized, `uv run pytest` still runs but two tests in `tests/test_driver.py` fail (the driver reads the training-set pin at spawn) and the real-store tests skip. Initialize the submodules before treating a red suite as a regression. `git submodule status` lines starting with `-` mean uninitialized. `tests/test_smoke.py` is the tripwire for the engine venv: it skips when `vendor/azimo/.venv` is absent and fails if `illumina` imports from anywhere but the submodule.

## The two venvs (D9) — never mix them

- `vendor/azimo/.venv` is the engine's environment, locked by azimo's own `uv.lock`. Nothing is ever installed into it. The engine under test must run byte-predictably.
- `.venv` at the lab root holds the lab's code and dev tools only.
- No lab module imports `illumina` in-process. The single exception is `src/illumina_lab/driver.py`, which is *spawned under azimo's interpreter* by `LocalRunner` with `PYTHONPATH=<repo>/src` so it can see the lab's schemas. The driver sets the run's env (`ILLUMINA_STORE`, `ILLUMINA_CACHE`, `ILLUMINA_RUN_LABEL`, `ILLUMINA_<PACK>_TARGET`, `ILLUMINA_MODEL*`, `LANGSMITH_PROJECT`) **before** importing illumina, because the engine reads env at import time.
- `illumina_interface.py` is the only place that knows where the engine lives (checkout, pack store, venv python, pin SHA). Call sites alias it as `illumina`.

Moving the engine pin: `git -C vendor/azimo checkout <sha>` and commit the gitlink. Both pins (azimo + training-set) are part of every experiment's identity, so moving a pin makes the same spec file a different experiment.

## Pipeline and module map

```
experiment.py      ExperimentSpec (name/canaries/wins/seeds/models — NO fitness field, D4/D16) → RunSpec (one cell)
naming.py          spec_hash(spec, azimo_sha, training_set_sha) = exp identity (sha12)
                   execution label  exp-<sha8>-<name>-<yyyymmdd>-<n>
                   run_id           <label>-<canary>-<win>-s<seed>     (becomes a directory name — kebab only)
canaries/          models.py (CanaryPointer / BugEntry / BugSite / Canary), loader.py (training-set reader,
                   structural validation), crosscheck.py (lab ground truth vs engine store must agree),
                   certify.py (shells to the store's ci/certify.sh — curation owns reconstruction)
orchestrator/      matrix.py (validate_experiment, expand → RunSpecs in deterministic order)
                   ledger.py (append-only JSONL events: submitted/running/finished/failed/attributed; resume oracle)
                   runner.py (Runner protocol; LocalRunner = one subprocess per beam, FIFO reap, per-run timeout)
driver.py          runs inside azimo's venv: stamps env + provenance.json, calls illumina.cli.run_graph(run_id=…),
                   dumps state.json (or error.json + exit 1)
facts.py           harvest_run / harvest_execution: artifacts → one FactsRow per run in facts.jsonl (idempotent per run_id)
judge/             replay.py (scratch-copy forge replay → win/fail/build-error/error)
                   counterfactual.py (vulnerable vs fixed replay → verdict table)
                   attribute.py (attribute_run: every PoC × every fix-carrying bug → attribution.json;
                   attribute_execution: every finished run of a label → attributions.jsonl + `attributed` event)
cli.py             `illumina-lab` dispatch: replay / counterfactual / attribute / certify
workspace.py       the ONLY module that knows where the lab persists (D15)
```

Not yet built (v0 PRs 8–10 in `docs/plans/v0.md`): the fitness registry (`fitness/`, strict-recall), `illumina-lab run`, and the per-bug miss taxonomy. Of plan PR 7 (judge integration), execution-level attribution, the `attributed` ledger event and re-attribution landed (GitHub PR #9); the automatic run → attribute → harvest hook did not — attribution is still a manual `attribute --label` step, and nothing in the lab yet drives `LocalRunner` end to end outside tests. Plan PR numbers and GitHub PR numbers differ (the stack was restacked), so cite which one you mean.

Status docs can lag the code: the "Status" section of `docs/plans/v0.md` is the most current, and the README's "Status & roadmap" still says PR 1. Trust `git log` and the code over both.

## Invariants that shape the code

**The leak boundary is a type boundary (D8/D20).** `CanaryPointer` (id, pack, target, snapshot_sha, target_subdir) has no ground-truth fields and is the *only* canary type execution stages (matrix, runner, driver, RunSpec) may touch. `Canary` (pointer + `bugs`) is judge-side only. `BugEntry.fix` / `sites` / `reference_poc` must never reach a RunSpec or a subprocess env. Do not add ground-truth fields to the pointer or to RunSpec. Layout metadata is allowed on the pointer: `target_subdir` (D24, the in-repo subtree materialized as the audit/PoC target, path-validated) lives there precisely because it is not ground truth.

**Facts are a view, never the truth (D4/D15).** Truth is the run artifacts (`artifacts/<label>/<run_id>/{state,runspec,provenance,error}.json`, azimo's `run.json`, the ledger). Harvest reads them generously and never computes judgments. In particular harvest *reads* `attribution.json`; it never replays. Because harvest is idempotent per `run_id`, a re-attribution does not update an already-harvested facts row — the current judgment view is `attributions.jsonl` (latest row per `(run_id, poc)`, via `attribute.latest_attributions()`), which is append-only so re-judging against new ground truth never rewrites history. Adding a metric must never require re-running experiments.

**One storage seam (D15).** All paths go through `workspace.py`. Layout under `$ILAB_WORKSPACE` (default `<repo>/runs/`, gitignored): `ledger.jsonl`, `facts.jsonl`, `attributions.jsonl`, `artifacts/<label>/<run_id>/`, `illumina-cache/beam/<label>/<run_id>/` (azimo's evidence tree, incl. `poc/*/attempt-*/`). Records are flat, join-keyed on `run_id`, DB-mappable.

**Attribution is counterfactual, not inferential (D22).** A PoC is about bug X iff it wins on the vulnerable snapshot and fails on the snapshot with X's fix applied. Validity comes first (a PoC that doesn't win on buggy code is `not-a-valid-exploit`). A patch that breaks the *build* is `patch-incompatible`, never a kill. There are two verdict vocabularies; don't conflate them:

- pair-level (`counterfactual.verdict`, one PoC × one fix): `confirmed`, `not-specific` (wins with the fix too), `not-a-valid-exploit`, `patch-incompatible`, `error`.
- run-level (`attribute`, one PoC × every fix-carrying bug, what lands in `attribution.json`): `confirmed:<bug>`, `confirmed-multiple`, `candidate-new-bug` (dies on no fix), `patch-incompatible`, `not-a-valid-exploit`, `error`.

Recorded-failed PoCs are never replayed (`not-a-valid-exploit` by the pipeline's own record); a PoC recorded successful that does not reproduce its win on the vulnerable replay is `error`, never a quiet attribution.

**Experiments are data, tests are code (D16).** Experiment specs assert nothing. Live tests assert run *validity* (a coverage record exists: `CoverageFacts.scans > 0`), never caught/missed.

**Dedupe and resume (D5/D10).** Rerunning the same spec skips cells whose latest ledger event is `finished`; the dedupe key is (spec hash, canary, win, seed), not run_id. Repeats come from `seeds`, never from rerunning.

**Observability gaps go upstream** to azimo (issue #172), not into lab workarounds. The lab keeps thin glue only.

## Environment variables

| var | meaning |
| --- | --- |
| `ILAB_WORKSPACE` | workspace root (default `<repo>/runs/`) |
| `ILAB_CANARY_STORE` | canary store root (default `vendor/illumina-training-set`) |
| `ILAB_LIVE_TESTS=1` | enables `@pytest.mark.live` tests |
| `ILAB_RUN_TIMEOUT_S` | per-beam wall clock from spawn (default 7200; 0 disables) |
| `ILLUMINA_FORGE` | forge binary for replays (else PATH, else `~/.foundry/bin/forge`) |

## Testing conventions

- Unit tests build **synthetic stores in `tmp_path`** (canary dirs with `canary.json`/`bugs.json`, fake engine stores with `packs/<pack>/{pack.json,win_conditions.json,targets/<t>.json}`) and point `ILAB_WORKSPACE` / `ILAB_CANARY_STORE` at them via `monkeypatch`.
- Runner tests use `tests/fake_driver.py` (stdlib only) through `LocalRunner(python=sys.executable, module="fake_driver", pythonpath=[tests])`; `"fail"` / `"slow"` in a run_id trigger the failure / timeout paths.
- Judge tests script `replay.run` via monkeypatch rather than running forge.
- Tests against the real submodules `pytest.skip` when the submodule is absent and double as **pin-drift tripwires** (the pinned store must fit the current schema and agree with the engine store). When a submodule pin moves, expect these to be the first to go red.
- Live tests call `require_live()` from `tests/conftest.py` and carry `pytestmark = pytest.mark.live`. `--strict-markers` is on; `vendor/` is excluded from collection.

## Style

- Ruff with pydocstyle **google** convention and `D401`: every public function and module has an imperative-mood docstring. Module docstrings explain *why* and cite the governing D-numbers. Tests are exempt from `D`/`UP`. Line length is unchecked (`E501` ignored).
- Pydantic models are `frozen=True`. Models parsed from authored input (`CanaryPointer`, `BugEntry`, `BugSite`, `ExperimentSpec`, `ModelConfig`, `RunSpec`) also set `extra="forbid"` so stray keys fail loudly; a `canary.json` carrying a `bugs` key is rejected on purpose.
- Errors are typed per layer (`RegistryError`, `ExperimentError`) and name the offending file/entry; validators collect *every* problem before raising.
- ids (canary, pack, target, win, bug, experiment name) are kebab-case `[a-z0-9-]+` and pins are full 40-hex SHAs; both are enforced by validators because they become path and ledger components.

## Docs bookkeeping

Each PR lands with a "bookkeeping" update: `docs/plans/v0.md` gets an **as-built** paragraph and its Status row, `docs/architecture.md` records any new row shape, and new decisions append to `docs/decisions.md` (superseded entries are marked, never deleted). Keep that habit when adding components or changing a schema.
