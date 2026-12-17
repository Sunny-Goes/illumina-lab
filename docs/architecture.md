# Architecture

Component shapes and data formats. Everything listed is built unless marked *(planned)*; the decisions behind each are in [decisions.md](decisions.md) (referenced as D*n*).

## Components

```
canaries/             the answer key: canary models, loader, engine-store cross-check
                      (data lives in illumina-training-set; D14, D19, D20)
illumina_interface.py where the engine lives: checkout, pack store, venv python (D9)
sources.py            run inputs → checkouts: a commit, branch or directory of illumina / the
                      training set becomes a checkout + SHA; per-commit engine venvs (D26)
forge/                (planned, v1) canary pointers → illumina pack store (pack.json, win table,
                      target manifests; D7)
orchestrator/         run matrix (canary × win × seed; D5), Runner (D12), ledger,
                      run (the end-to-end pipeline and the pool behind `illumina-lab run`; D25);
                      folds (D21) are planned
facts.py              run folder + final state → facts (D4)
judge/                replay + counterfactual + attribute: PoC→bug attribution by
                      counterfactual replay against fix patches (D22); the per-bug
                      outcomes + failure taxonomy (D6) are deferred past v0
fitness/              pluggable pure functions over recorded results, registered by name (D4);
                      strict-recall is the first (D27)
score.py              `illumina-lab score`: gather facts + verdicts + bugs → a fitness function
controls/             the registry of pure functions ControlInput → ControlResult (D29); constant_verdict.py (R2) is the first
health.py             `illumina-lab health`: gather an experiment's facts → the answer of every control
compare.py            `illumina-lab compare`: two experiments → cells, score and health over the cells valid on both (D30)
identity.py           an experiment resolved: spec + engine and canary-store commits → spec hash
validity.py           did a run measure the detector at all (valid / invalid / failed)
cli.py                the `illumina-lab` console script: run / score / replay / counterfactual / attribute / certify (D17)
```

The optimizer is **not** a component — it is a separate repo behind the contract in D13.

## Data formats

- **Canary entry** — `canaries/<codebase>/<snapshot>/` in the training-set: `canary.json`
  (the `CanaryPointer`: id, pack, target, snapshot_sha, target_subdir, links, notes) + `bugs.json` (`BugEntry` rows:
  files, severity, win, source; plus the counterfactual ground truth — `fix` patch,
  `sites`, `reference_poc`, D22). Validated per D2/D3/D8 and cross-checked against the
  engine's store.
- **RunSpec** — one matrix cell: `{ run_id, label, canary_id, pack, target, win, seed, models, illumina_sha }`, self-contained and serializable (D12).
- **Ledger** — append-only JSONL, one row per run *event* (`submitted`/`running`/`finished`/`failed`/`invalid`/`attributed`): `{ts, event, run_id, label, spec, cell: {canary, win, seed}, …}`. A run's state is its latest lifecycle event (`attributed` annotates, it is not a state; `invalid` marks a finished run that never hunted and re-queues it — D25); dedupe keys on (spec hash, canary, win, seed) since run ids embed the execution label (D10).
- **Facts** — append-only `facts.jsonl`, one `FactsRow` per run: identity (run_id, label, spec hash, cell), pins (illumina + training-set SHAs from the driver's `provenance.json`), the commit and dirty flag the engine itself reported (`engine_commit`, `engine_dirty`, from `run.json`), target commit, findings + by-status counts, poc inputs/runs, attributions (read back from `attribution.json` — harvest never replays, D4), aggregated coverage (files read, tool calls, LLM calls, probes, scans, errored — read from the state dump's `detector_output.coverage`, or the top-level `coverage` of pre-illumina-#194 runs), resolved models per role, duration, **route outcomes** (`routes`: one `RouteFacts` per route the detector checked — site file / function signature / line range, `path_validated`, `grounding_status`, `repair_attempts`, `repair_outcome`, `emission`, suppression, reasons; a field the engine did not write stays `None` or empty, D28) and the engine's **failure codes** (`failures`, `error_category`, `error_category_version`, `run_schema_version`; `coverage.errored_category` and `coverage.entries`, one compact record per detector branch). Sources: state dump + runspec + provenance + illumina's run.json + the ledger. Harvested idempotently per run_id; facts are a re-derivable view, never the truth (D4, D15), and `illumina-lab harvest` derives the whole file again from the artifacts (D28).
- **Execution record** — `artifacts/<label>/execution.json`, written by `illumina-lab run` before the first beam: `{label, spec_hash, spec, source, illumina_sha, illumina_source, training_set_sha, training_set_source, allow_dirty, started_at}` (the `*_source` fields keep what was typed: a branch, a directory, or empty for the default) — the spec hash traced back to what was asked (D25).
- **Attributions** — append-only `attributions.jsonl`, one row per judged PoC: `{label, run_id, attributed_at, poc, workspace, command, verdict, fixed, …}`. The current judgment is the latest row per `(run_id, poc)`; re-attribution appends, never rewrites. `illumina-lab run`'s summary reads verdicts from here, falling back to the facts row.
- **attribution.json** — written by `illumina-lab attribute` next to the run's `run.json` in illumina's cache: `{records: [{poc, workspace, verdict, fixed: {bug_id: result}, …}]}` with verdicts `confirmed:<bug>` / `confirmed-multiple` / `candidate-new-bug` / `patch-incompatible` / `not-a-valid-exploit` / `no-fix-patches` / `error` (D22).

## Naming (D10)

- experiment spec hash: 12 hex characters, stored bare in the ledger and facts (`spec`) and in the execution record (`spec_hash`)
- execution label: `exp-<sha8>-<name>-<yyyymmdd>-<n>` — the first 8 of the hash, the experiment's name, the day, and the next free index (→ `ILLUMINA_RUN_LABEL`, `LANGSMITH_PROJECT`)
- beam run id: `<label>-<canary>-<win>-s<k>` (passed as invoke input; at most 128 characters, the engine's cap)

## Seams into illumina

- Runs: in-process driver calling `illumina.cli.run_graph`, one subprocess per beam (D9).
- Results: the returned final state + `run.json` + the evidence folder tree (until illumina#172 lands).
- Attribution: discovers PoC workspaces via illumina's evidence layout (`beam/<run>/poc/*/attempt-*/`) and writes `attribution.json` next to `run.json`; a machine-readable workspace index is part of illumina#172 (D22).
- Replays: `--replay` for the decider seam (generic env var after the #172 buglet fix); PoC replay after #172.
