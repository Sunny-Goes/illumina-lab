# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

illumina-lab is the evaluation harness for **illumina** (repo `Sunny-Goes/illumina`, Python package `illumina`), a smart-contract auditing engine. The lab runs illumina "beams" against **canaries** (codebases pinned at a commit with known, documented bugs), harvests each run into **facts**, and judges which planted bugs a run actually caught. The engine under test and the ground truth both live in pinned git submodules under `vendor/`; this repo holds only the glue.

Vocabulary used everywhere in code and docs: canary, beam (one pack × one win condition), run matrix (canary × win × seed), facts, fitness, folds. Decisions are numbered **D1–D31** in `docs/decisions.md` and cited by number in docstrings; read the relevant D-entry before changing behavior it governs.

## Commands

```bash
# one-time setup
git submodule update --init          # vendor/illumina + vendor/illumina-training-set (or clone with --recurse-submodules)
uv sync                              # the lab's venv (.venv) — code + pytest + ruff
cd vendor/illumina && uv sync           # the ENGINE's venv (vendor/illumina/.venv) — only needed for live beams and the smoke test

# tests (offline by default; live tests skip unless ILAB_LIVE_TESTS=1)
uv run pytest
uv run pytest tests/test_runner.py::test_failed_run        # one test
uv run pytest -k counterfactual                            # by keyword

# live tests — opt-in, each gated by ILAB_LIVE_TESTS=1
ILAB_LIVE_TESTS=1 uv run pytest tests/test_beam_live.py     # one real honk beam: needs illumina venv + provider key (e.g. ANTHROPIC_API_KEY) + network; spends tokens
ILAB_LIVE_TESTS=1 uv run pytest tests/test_run_live.py      # `illumina-lab run` on experiments/honk-smoke.json end to end: same needs as above; spends tokens
ILAB_LIVE_TESTS=1 uv run pytest tests/test_certify_live.py  # training-set ci/certify.sh against this lab's judge: needs forge + network; no tokens

# lint (ruff only; no formatter is configured)
uv run ruff check .

# the console script
uv run illumina-lab run experiments/honk-smoke.json [--dry-run] [--parallel N] [--no-attribute] [--allow-dirty]             # one experiment file, end to end
uv run illumina-lab run <exp.json> --illumina <sha|branch|dir> --training-set <sha|branch|dir>                                # on another engine / canary store (D26)
uv run illumina-lab score <exp.json | spec-hash> [--illumina X --training-set Y] [--fitness strict-recall] [--json]            # score recorded results; runs nothing (D27)
uv run illumina-lab health <exp.json | spec-hash> [--illumina X --training-set Y] [--control NAME] [--json]                    # one answer per control: did a requirement hold (D29)
uv run illumina-lab compare <baseline> <candidate> | <exp.json> --baseline <commit> --candidate <commit> [--fitness F] [--json]  # two experiments side by side (D30)
uv run illumina-lab harvest                                                                                                # re-derive facts.jsonl from the recorded artifacts; runs and judges nothing (D28)
uv run illumina-lab replay <workspace> [--patch P --strip 3 --target-dir lib/target]
uv run illumina-lab counterfactual <workspace> --canary-dir <dir> --bug <id> --strip 3 --target-dir lib/target
uv run illumina-lab attribute <beam-run-dir> --canary-dir <dir> --strip 3 --target-dir lib/target [--no-write] [--json]   # single run
uv run illumina-lab attribute --label <execution-label> [--dry-run] [--force]                                              # whole execution
uv run illumina-lab certify <canary-id>                                                                                    # pre-beam ground-truth gate (needs forge)
```

Each subcommand owns its argparse (`illumina-lab <sub> --help`). Things the help text won't make obvious:

- `run` exits 0 when every cell holds a valid run, 1 otherwise, 2 when it cannot run; caught/missed never affects it (D25). `--dry-run` writes nothing and exits 2 if something (missing engine venv, missing forge, a dirty vendor checkout) would block a real run. Rerunning the same file is how failed and invalid cells are retried.
- `--illumina` / `--training-set` default to the submodule pins. A branch is fetched and resolved to its remote head at that moment; only the SHA is recorded, so the same command on another day can be a different experiment. A named commit is checked out under `$ILAB_WORKSPACE/checkouts/<repo>/<sha>/` (a git worktree of the submodule's repository, so the submodule must be initialized) and, for the engine, gets its own venv via `uv sync --frozen` on the first real run. Even `--dry-run` creates that checkout. A directory is used as it stands and is never installed into.
- `score` exits 0 whenever a score was produced, whatever its value, and 2 when it could not be. With a file it needs the same `--illumina` / `--training-set` the experiment was run with (they are part of the identity); a spec hash already names both. Bugs are read from the canary store at the experiment's own training-set commit.
- `health` exits like `score`: 0 whenever a report was produced, even when a control fails, and 2 when it could not be. It names the experiment the same way.
- An experiment file with `"stop_after": "detector"` ends every beam after the detector (D31): no decider, no PoC, no attribution and no forge needed. It needs an engine whose `run_graph` takes `stop_after`; an older one fails the cell before the beam starts. The field is part of the spec hash only when set.
- `compare` takes two experiments (spec hashes, or files read on the default engine), baseline first, or one file with `--baseline` / `--candidate` engine commits. It scores and judges both sides only on the cells (canary × win) valid on both, lists the rest, names every difference between the identities, and never declares a winner. Exit 0 when produced, 2 when not.
- `--strip` / `--target-dir` default to `1` / `.` for `replay`, `counterfactual` and single-run `attribute`, but illumina PoC workspaces materialize the target at `lib/target` rooted at a subtree, so real workspaces need `--strip 3 --target-dir lib/target`. `attribute --label` already defaults to those values.
- `attribute --label` skips runs that did not finish (an `error.json`, or a ledger state of failed/running, which covers timeouts and live beams) and runs already judged; `--force` re-attributes (how new fix patches reach old runs); `--dry-run` prints the plan and replays nothing.
- Single-run `attribute` exits 1 unless at least one verdict is `confirmed*`, so a non-zero exit is not necessarily a harness failure.
- `certify` shells to the store's `ci/certify.sh` with `LAB_CMD` pointed back at this CLI: every bug with a fix and a reference PoC must win on the vulnerable snapshot and die on the fixed one.

Without the submodules initialized, `uv run pytest` still runs but two tests in `tests/test_driver.py` fail (the driver reads the training-set pin at spawn) and the real-store tests skip. Initialize the submodules before treating a red suite as a regression. `git submodule status` lines starting with `-` mean uninitialized. `tests/test_smoke.py` is the tripwire for the engine venv: it skips when `vendor/illumina/.venv` is absent and fails if `illumina` imports from anywhere but the submodule.

## The two venvs (D9) — never mix them

- `vendor/illumina/.venv` is the engine's environment, locked by illumina's own `uv.lock`. Nothing is ever installed into it. The engine under test must run byte-predictably.
- `.venv` at the lab root holds the lab's code and dev tools only.
- No lab module imports `illumina` in-process. The single exception is `src/illumina_lab/driver.py`, which is *spawned under illumina's interpreter* by `LocalRunner` with `PYTHONPATH=<repo>/src` so it can see the lab's schemas. The driver sets the run's env (`ILLUMINA_STORE`, `ILLUMINA_CACHE`, `ILLUMINA_RUN_LABEL`, `ILLUMINA_<PACK>_TARGET`, `ILLUMINA_MODEL*`, `LANGSMITH_PROJECT`) **before** importing illumina, because the engine reads env at import time. It also deletes any inherited `ILLUMINA_MODEL` / `ILLUMINA_MODEL_*` first (`driver.apply_env`), so the spec is the only source of model choice; every other variable in the operator's shell (provider keys, `ILLUMINA_OPENROUTER_PROVIDER`, token budgets) still passes through and is not part of the spec hash.
- `illumina_interface.py` is the only place that knows where the engine lives (checkout, pack store, venv python, pin SHA). Call sites alias it as `illumina`. Its `root()` honours `ILAB_ENGINE`, exactly as the canary loader honours `ILAB_CANARY_STORE`; `sources.activated` sets both for the duration of a run, so every stage and every spawned beam sees the pair the run chose.
- With engine commits as run inputs (D26) there is one engine venv **per checkout**: the submodule's, plus one inside each `checkouts/illumina/<sha>/` the lab made. The lab builds only the latter.

The submodule pins are the **default** engine and canary store, not the only ones. Moving a default: `git -C vendor/illumina checkout <sha>` and commit the gitlink. Both commits (illumina + training-set) are part of every experiment's identity, so a different one, whether by moving a pin or by `--illumina` / `--training-set`, makes the same spec file a different experiment.

## Pipeline and module map

```
experiment.py      ExperimentSpec (name/canaries/wins/seeds/models/stop_after — NO fitness field, D4/D16; stop_after D31) → RunSpec (one cell)
identity.py        Experiment = spec + engine/store commits → spec hash; from_file (run, score) / from_hash (readers,
                   via execution.json); named() resolves a reader's file-or-hash argument (score, health)
validity.py        status_of / invalid_reason: did a run measure the detector at all (run and score both filter on it)
fitness/           the registry of pure functions ScoreInput → Score (D4, D27); strict_recall.py is the first
score.py           `illumina-lab score`: gather(facts by spec hash, latest verdicts, judged runs, bugs) → fitness
controls/          the registry of pure functions ControlInput → ControlResult (D29); constant_verdict.py (R2) is the first
health.py          `illumina-lab health`: gather(facts by spec hash) → every control's answer
compare.py         `illumina-lab compare`: two Experiments → Comparison (cells, score and health over the common cells, D30)
sources.py         run inputs → checkouts: resolve(name, commit|branch|dir|None) → Checkout(root, sha, managed);
                   the checkout cache, per-commit engine venvs, activated() (D26)
naming.py          spec_hash(spec, illumina_sha, training_set_sha) = exp identity (sha12)
                   execution label  exp-<sha8>-<name>-<yyyymmdd>-<n>
                   run_id           <label>-<canary>-<win>-s<seed>     (becomes a directory name — kebab only)
canaries/          models.py (CanaryPointer / BugEntry / BugSite / Canary), loader.py (training-set reader,
                   structural validation), crosscheck.py (lab ground truth vs engine store must agree),
                   certify.py (shells to the store's ci/certify.sh — curation owns reconstruction)
orchestrator/      matrix.py (validate_experiment, expand → RunSpecs in deterministic order)
                   ledger.py (append-only JSONL events: submitted/running/finished/failed/invalid/attributed; resume oracle)
                   runner.py (Runner protocol: submit / wait / done; LocalRunner = one subprocess per beam, per-run timeout)
                   run.py (run_experiment: load → identify → preflight → plan → execute → attribute → harvest →
                   summary; the only caller that chains the stages, and the only pool: execute() caps
                   concurrency and reaps whichever run ends first — D25)
driver.py          runs inside illumina's venv: stamps env + provenance.json, calls illumina.cli.run_graph(run_id=…),
                   dumps state.json (or error.json + exit 1)
facts.py           harvest_run / harvest_execution: artifacts → one FactsRow per run in facts.jsonl (idempotent per run_id);
                   RouteFacts (the detector's per-route verdicts) and the engine's failure codes ride the row (D28);
                   rebuild() / `illumina-lab harvest` derive the whole file again
judge/             replay.py (scratch-copy forge replay → win/fail/build-error/error)
                   counterfactual.py (vulnerable vs fixed replay → verdict table)
                   attribute.py (attribute_run: every PoC × every fix-carrying bug → attribution.json;
                   attribute_execution: every finished run of a label → attributions.jsonl + `attributed` event)
cli.py             `illumina-lab` dispatch: run / score / health / compare / harvest / replay / counterfactual / attribute / certify
workspace.py       the ONLY module that knows where the lab persists (D15)
```

Not yet built (v0 plan PR 10 in `docs/plans/v0.md`): the per-bug miss taxonomy. Also absent: any detector-level metric, repeated-run statistics (so `compare` reports movements, not significance), controls beyond R2 (issue #34), and token/cost facts. Nothing acts on the engine's failure codes yet: validity still reads the free-text `errored`. The engine and the canary store are run inputs (D26), but the submodules are still there as the defaults and as the subject of the real-store tripwire tests; removing them is not done. Plan PR numbers and GitHub PR numbers differ (the stack was restacked), so cite which one you mean.

Status docs can lag the code: the "Status" section of `docs/plans/v0.md` is the most current. Trust `git log` and the code over it. In `docs/decisions.md`, an italic "Amended" or "Superseded" note under an entry overrides the entry's original text.

## Invariants that shape the code

**The leak boundary is a type boundary (D8/D20).** `CanaryPointer` (id, pack, target, snapshot_sha, target_subdir) has no ground-truth fields and is the *only* canary type execution stages (matrix, runner, driver, RunSpec) may touch. `Canary` (pointer + `bugs`) is judge-side only. `BugEntry.fix` / `sites` / `reference_poc` must never reach a RunSpec or a subprocess env. Do not add ground-truth fields to the pointer or to RunSpec (`RunSpec.illumina_sha`, the engine commit a cell must run on, is execution identity, not ground truth). Layout metadata is allowed on the pointer: `target_subdir` (D24, the in-repo subtree materialized as the audit/PoC target, path-validated) lives there precisely because it is not ground truth.

**Facts are a view, never the truth (D4/D15).** Truth is the run artifacts (`artifacts/<label>/<run_id>/{state,runspec,provenance,error}.json`, illumina's `run.json`, the ledger). Harvest reads them generously and never computes judgments. In particular harvest *reads* `attribution.json`; it never replays. Harvest copies route outcomes and failure codes as the engine wrote them; a field the engine did not write stays `None` or empty, never a verdict (D28). Because harvest is idempotent per `run_id`, a re-attribution does not update an already-harvested facts row (only `illumina-lab harvest`, which rebuilds every row from the artifacts, does) — the current judgment view is `attributions.jsonl` (latest row per `(run_id, poc)`, via `attribute.latest_attributions()`), which is append-only so re-judging against new ground truth never rewrites history. `run`'s summary reads verdicts from that view (falling back to the facts row), so it reflects a later `attribute --force`; anything else that needs a verdict should do the same, not read `FactsRow.attributions`. Adding a metric must never require re-running experiments.

**One storage seam (D15).** All paths go through `workspace.py`, which also holds the one tolerant artifact reader (`workspace.read_json`: absent or malformed reads as `{}`). Layout under `$ILAB_WORKSPACE` (default `<repo>/runs/`, gitignored): `ledger.jsonl`, `facts.jsonl`, `attributions.jsonl`, `checkouts/<repo>/<sha>/` (a cache of commits named as run inputs; deletable, but run `git -C vendor/<repo> worktree prune` afterwards or let the next run do it), `artifacts/<label>/execution.json` (what the execution was asked to run), `artifacts/<label>/<run_id>/`, `illumina-cache/beam/<label>/<run_id>/` (illumina's evidence tree, incl. `poc/*/attempt-*/`). Records are flat, join-keyed on `run_id`, DB-mappable.

**Attribution is counterfactual, not inferential (D22).** A PoC is about bug X iff it wins on the vulnerable snapshot and fails on the snapshot with X's fix applied. Validity comes first (a PoC that doesn't win on buggy code is `not-a-valid-exploit`). A patch that breaks the *build* is `patch-incompatible`, never a kill. There are two verdict vocabularies; don't conflate them:

- pair-level (`counterfactual.verdict`, one PoC × one fix): `confirmed`, `not-specific` (wins with the fix too), `not-a-valid-exploit`, `patch-incompatible`, `error`.
- run-level (`attribute`, one PoC × every fix-carrying bug, what lands in `attribution.json`): `confirmed:<bug>`, `confirmed-multiple`, `candidate-new-bug` (survives every fix), `patch-incompatible`, `not-a-valid-exploit`, `no-fix-patches` (the canary has none; nothing is replayed), `error`. A fixed leg that could not be run (patch did not apply, timeout) makes the verdict `error`, never `candidate-new-bug`.

Recorded-failed PoCs are never replayed (`not-a-valid-exploit` by the pipeline's own record); a PoC recorded successful that does not reproduce its win on the vulnerable replay is `error`, never a quiet attribution.

**A score is a view too (D4/D27).** Fitness functions are pure: `ScoreInput → Score`, no file reads, no beams, no replays; `score.gather` does the reading. Fitness is never part of an experiment's identity or of `ExperimentSpec`. In strict recall only `caught` and `missed` enter the fraction; `not-measured` (no valid, attributed run in the bug's cell) and `not-scoreable` (no fix patch) are reported beside it and must never be folded into misses. A new metric registers beside `strict-recall` with `@fitness.register("name")`.

**A control is a view too (D29).** Controls are pure: `ControlInput → ControlResult`, no file reads; `health.gather` does the reading. A control names the requirement id it judges (illumina's `agents/requirements.md`), answers `pass` / `fail` / `no-data`, and reads valid runs only. `no-data` is never a pass, and a verdict the engine did not record is never counted. Do not add per-step exceptions to make a control pass: the check stays literal and a fail is diagnosed, not excused. A new control registers beside `constant-verdict` with `@controls.register("name")`.

**A comparison computes nothing of its own (D30).** `compare` applies the existing fitness function and controls to both sides, restricted to the cells valid on both. Do not add a number that exists only in the comparison, and do not make it rank the sides.

**Experiments are data, tests are code (D16).** Experiment specs assert nothing. Live tests assert run *validity*, never caught/missed. Valid means a scan record exists **and did not error** (`validity.invalid_reason`): the engine exits 0 when the provider call dies (missing key, dropped connection) and still writes an `llm_scan` record with `errored` set, so `scans > 0` alone passes on a run that never reached a model.

**Dedupe and resume (D5/D10/D25).** Rerunning the same spec skips cells that have a run whose *state* is `finished`; the dedupe key is (spec hash, canary, win, seed), not run_id. A run's state is its latest lifecycle event: `attributed` is an annotation and is skipped (`ledger.state_by_run`), and `invalid` (finished but never hunted) re-queues the cell like a failure. Read returncode/duration from `ledger.outcome_by_run`, not the latest row. A rerun mints a new label, so one spec's results span labels — read by spec hash, as `run.outcomes` does. The spec hash sorts `canaries`/`wins`. Repeats come from `seeds`, never from rerunning.

**Observability gaps go upstream** to illumina (issue #172), not into lab workarounds. The lab keeps thin glue only.

## Environment variables

| var | meaning |
| --- | --- |
| `ILAB_WORKSPACE` | workspace root (default `<repo>/runs/`) |
| `ILAB_CANARY_STORE` | canary store root (default `vendor/illumina-training-set`) |
| `ILAB_ENGINE` | engine checkout root (default `vendor/illumina`); `run --illumina` sets it per run |
| `ILAB_LIVE_TESTS=1` | enables `@pytest.mark.live` tests |
| `ILAB_RUN_TIMEOUT_S` | per-beam wall clock from spawn (default 7200; 0 disables) |
| `ILLUMINA_FORGE` | forge binary for replays (else PATH, else `~/.foundry/bin/forge`) |

## Testing conventions

- Unit tests build **synthetic stores in `tmp_path`** (canary dirs with `canary.json`/`bugs.json`, fake engine stores with `packs/<pack>/{pack.json,win_conditions.json,targets/<t>.json}`) and point `ILAB_WORKSPACE` / `ILAB_CANARY_STORE` at them via `monkeypatch`.
- Runner and `run` tests use `tests/fake_driver.py` (stdlib only) through `LocalRunner(python=sys.executable, module="fake_driver", pythonpath=[tests])`; substrings of the run_id pick the path: `"fail"` / `"slow"` (failure / timeout), `"invalid"` (no coverage record), `"flaky"` (invalid the first time only), `"poc"` (leaves a PoC attempt). Since canary ids ride the run_id, name synthetic canaries accordingly. `tests/test_run.py` stubs `illumina_interface.root` / `pin_sha` / `dirty`, because `tmp_path` stores are not git checkouts.
- Judge tests script `replay.run` via monkeypatch rather than running forge.
- Tests against the real submodules `pytest.skip` when the submodule is absent and double as **pin-drift tripwires** (the pinned store must fit the current schema and agree with the engine store). When a submodule pin moves, expect these to be the first to go red.
- Live tests call `require_live()` from `tests/conftest.py` and carry `pytestmark = pytest.mark.live`. `--strict-markers` is on; `vendor/` is excluded from collection.

## Style

- Ruff with pydocstyle **google** convention and `D401`: every public function and module has an imperative-mood docstring. Module docstrings explain *why* and cite the governing D-numbers. Tests are exempt from `D`/`UP`. Line length is unchecked (`E501` ignored).
- Pydantic models are `frozen=True`. Models parsed from authored input (`CanaryPointer`, `BugEntry`, `BugSite`, `ExperimentSpec`, `ModelConfig`, `RunSpec`) also set `extra="forbid"` so stray keys fail loudly; a `canary.json` carrying a `bugs` key is rejected on purpose.
- Errors are typed per layer (`RegistryError`, `ExperimentError`) and name the offending file/entry; validators collect *every* problem before raising.
- Run ids must fit the engine's 128-character cap (`naming.MAX_RUN_ID`, copied from illumina's `core/beam/store.py` and guarded by a tripwire test); `run` refuses an oversized matrix before spawning. The smoke experiments sit at about 122, so keep experiment names short.
- ids (canary, pack, target, win, bug, experiment name) are kebab-case `[a-z0-9-]+` and pins are full 40-hex SHAs; both are enforced by validators because they become path and ledger components.

## Docs bookkeeping

Each PR lands with a "bookkeeping" update: `docs/plans/v0.md` gets an **as-built** paragraph and its Status row, `docs/architecture.md` records any new row shape, and new decisions append to `docs/decisions.md` (superseded entries are marked, never deleted). Keep that habit when adding components or changing a schema.
