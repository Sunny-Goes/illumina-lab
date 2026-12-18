# Decisions register

The decisions behind illumina-lab, numbered and dated, with the why. New decisions append; superseded ones are marked, never deleted.

## D1 — Historical bugs over seeded bugs

Canaries are real bugs from published audits and Immunefi programs, not seeded bugs. Real bugs carry real exploit logic, real severity, and a real fix commit to diff against. The seeded honk canaries (`Sunny-Goes/aztec-packages` fork) remain as the development target — zero curation cost, already judged by illumina's live canary test.

## D2 — Snapshot validity is mechanically proven, not trusted

A canary pins a commit at which **all** its ground-truth bugs provably coexist: for each bug, the pre-fix hunk of the fix commit's diff must appear verbatim at the snapshot. This is enforced by a registry validator (hunk-presence check), not by manual curation trust. A bug introduced *after* the snapshot (e.g. by an earlier fix) invalidates the snapshot choice.

## D3 — GitHub-centric fetch in v1

illumina's target loader assumes GitHub (repo slug → clone; per-file fallback via `raw.githubusercontent.com`). Forks under the org guarantee pin durability; upstream repos are allowed with a SHA-reachability validator that tells us when a pin must be forked. Arbitrary git hosts become an upstream patch if ever needed.

## D4 — Facts and fitness are separate layers

The lab harvests a fixed, append-only **facts** schema per run (findings, coverage, tool calls, LLM calls, tokens, cost, durations, models, run identity) — generously, including data no current metric uses. **Fitness** functions are pure, pluggable `facts → score` functions, registered by name and selected per experiment. Minimal fitness: strict recall on planted bugs. Consequence: new metrics never require re-running experiments.

## D5 — Run matrix = canary × win × seed, grown in that order

One beam is one pack × one win condition. The matrix adds seeds (repetitions — the pipeline is nondeterministic even at temperature 0). Rollout order: single run first, then multiple wins per canary, then seeds, then scale. Statistics (per-run recall, caught@k) before multi-repo scaling: without repetitions no signal is distinguishable from noise.

## D6 — Detection-level judgment first

A bug counts as found when the pipeline flags the seeded site (a constructed PoCInput or a non-dismissed finding at the location) — the same bar illumina's live canary test uses. PoC-confirmed judgment is a later track: it needs docker, a Foundry-buildable repo, and slashes measured recall. Graded outcomes (confirmed > poc_input > finding at location > finding in file > nothing) refine the v0 binary.

*Superseded for the found end by D22 (2026-11): what counts as caught is a PoC counterfactually attributed to the bug, not a finding at the site. The location-graded ladder survives only as the design of the deferred miss taxonomy.*

## D7 — Generic pack banks, per-codebase target manifests

Pack knowledge banks (win conditions, invariants, mechanisms) are generic across canaries, so the lab measures engine generalization rather than per-codebase authoring effort. Win tables are lifted from Immunefi scope pages (impact lists with criticality). Per-codebase data is limited to the target manifest (repo, SHA, in-scope files) plus registry metadata. illumina is expected to remove `invariants.json`; the forge invests accordingly.

## D8 — Ground truth is structurally unreachable by the detector

The detector's world is the in-scope sources plus the `tool_root` sandbox. Hygiene rules: methodology docs and `bugs.json` live outside every `sparse` path; the pinned snapshot commit *predates* the docs commit (the fetched tree contains no docs at all, and stays byte-identical to upstream); pack/manifest naming never telegraphs the bug into a prompt; a CI leak check greps the resolved `tool_root` for bug ids, fix SHAs, and marker words.

## D9 — Subprocess-per-beam isolation; illumina pinned and untouched

Each beam runs as its own OS process with its own env dict (`ILLUMINA_STORE`, `ILLUMINA_CACHE`, `ILLUMINA_<PACK>_TARGET`, `ILLUMINA_MODEL*`, `LANGSMITH_PROJECT`, `ILLUMINA_RUN_LABEL`). illumina is a pinned submodule using its own locked venv (`uv.lock`) — the engine under test is never contaminated by lab dependencies. Runs are `--local`/in-process only: the dev server cannot receive per-run env.

## D10 — Naming: spec hash, execution label, minted run ids

An experiment **spec** (canary set, wins, seeds, illumina SHA, store snapshot, models, fitness config) hashes to `exp-<sha12>` — same spec, same id, so reruns dedupe and reproducibility is checkable. One **execution** of a spec is `<exp>-<yyyymmdd>-<n>`, used as `ILLUMINA_RUN_LABEL` and `LANGSMITH_PROJECT`. Each beam cell's `run_id` is lab-minted (`<label>-<canary>-<win>-s<k>`, kebab-safe — it becomes a directory name) and passed as invoke input, which illumina's `ingest` honors.

*Amended as built: the hash covers the spec's content (name, canaries, wins, seeds, models — lists sorted, D25) plus the illumina and training-set SHAs, and is stored as 12 bare hex characters. It has no fitness config: fitness is not part of the spec (D4 — a new metric must never change an experiment's identity). The label is `exp-<sha8>-<name>-<yyyymmdd>-<n>`. The engine key inside the serialized hash input remains `azimo` after the repository rename so existing experiment identities stay stable.*

## D11 — Observability goes upstream

illumina owns run truth; the lab owns experiment truth. Missing run-side primitives (CLI state dump, complete `run.json` with `poc_inputs` payloads, PoC replay entry point, the `ILLUMINA_HONK_REPLAY` hardcode) are filed upstream as [illumina#172](https://github.com/Sunny-Goes/illumina/issues/172) (milestone M2). The lab keeps only thin glue: a driver that calls `run_graph` and serializes the result.

## D12 — Runner abstraction, local first

A `Runner` protocol: `submit(RunSpec) → handle`, `wait(handle) → artifacts`. `LocalRunner` is a subprocess pool. `RemoteRunner` ships self-contained RunSpecs to a provider and pulls back run-folder tarballs; LangSmith centralizes traces regardless of where a run executed, so token harvesting is identical locally and remotely. illumina itself needs no GPU (models are API calls); self-hosted models plug in via the OpenAI-compatible endpoint override illumina already supports.

## D13 — The optimizer is a separate repo behind a contract

The lab exposes exactly three things: an **experiment API** (submit run matrix → facts), a **workspace + editable-surface manifest** (an illumina checkout and what may be edited), and a **fitness function**. The autoresearch repo owns the report agent (reads lab facts + the illumina codebase, writes the diagnostic narrative) and the updater agent (proposes patches). The deterministic failure taxonomy (never-read / no-hypothesis / dismissed / poc-failed) stays lab-side because it needs the ground-truth join — which also makes leak control a lab-side policy decision. harness2 is a candidate citizen behind this boundary, not a dependency.

## D14 — Schemas are N-agnostic from day one

The registry, run matrix, ledger, and facts schema never special-case one codebase. Rollout is purely registry growth: 1 codebase → 2 → N.

## D15 — Storage: one seam module, local files first, DB-shaped records

All lab persistence (ledger, facts, artifact paths) flows through a single workspace module — no scattered file access, but no storage abstraction ceremony either. Ledger and facts are flat, join-keyed JSONL records (`run_id` joins everything) that map 1:1 to table rows, so a DuckDB/SQLite/Postgres backend is a one-module swap later. Run artifacts (evidence trees, transcripts) stay files under any backend; a DB would hold metadata only.

## D16 — Experiments are data, tests are code

An experiment file is a declarative spec (canaries × wins × seeds × models × fitness selection), committed and hashed into the `exp-<sha12>` id — it asserts nothing by itself. The pytest suite verifies the lab's own code. The live-gated acceptance test consumes an experiment and asserts run *validity* (the coverage gate: the hunt actually happened), never that a bug was caught — caught/missed is the metric, read off the scoreboard, not a CI assertion.

*Amended as built: the spec carries no fitness selection (`ExperimentSpec` rejects unknown keys); a score is chosen when facts are read, not when runs are made. "Committed" is a convention, not enforced: `run` accepts any path and records the spec it ran in the execution record (D25). Validity is a scan record that exists and did not error.*

## D17 — The console script is `illumina-lab`

Explicit over terse (`lab` would collide): `illumina-lab = illumina_lab.cli:main`, mirroring illumina's `illumina = illumina.cli:main`.

## D18 — The lab compares executors, not just illumina versions

The Runner protocol and the facts/judge/fitness pipeline are executor-agnostic. A baseline agent — a vanilla prompted agent, or an off-the-shelf coding agent via harness2's substrates — is a second driver behind the same Runner seam, run against the same canaries, harvested into the same facts schema, joined to the same ground truth, scored by the same fitness. That yields the "illumina vs a normal agent" scoreboard: the baseline every illumina improvement claim is measured against. Pinned external baselines live under `vendor/` like illumina.

## D19 — Canary data lives in the training-set from day one

No in-lab fixtures: the lab's first canaries (the four seeded honk snapshots) were authored directly in `illumina-training-set`, pinned as `vendor/illumina-training-set`. The format is validated against its final home immediately, ground truth is version-pinned (every experiment records which training-set SHA judged it), and v1 has no migration. Lab unit tests use synthetic tmp_path stores; integration tests use the submodule.

## D20 — The leak boundary is a type boundary

Execution stages are typed to accept only `CanaryPointer` (id/pack/target/snapshot_sha) — a type with no ground-truth fields — so "ground truth never reaches the detector" (D8) is enforced by the shapes, not by discipline. Only the judge receives a full `Canary` (pointer + bugs). The runner builds its subprocess env from a pointer, so no code path can serialize the answer key into a run.

## D21 — Folds split by codebase namespace

The training-set groups snapshots under `canaries/<codebase>/`, so one codebase may carry several snapshots (different commits, different coexisting bug subsets). Train/eval/test splits therefore assign whole namespaces to folds, never individual snapshots or bugs — two plether snapshots in different folds would leak codebase-specific tuning into the test fold.

## D22 — Attribution is counterfactual, not inferential

The PoC→bug binding is an experiment, not a location inference: replay the PoC on the vulnerable snapshot (must win) and on the same snapshot with the bug's fix patch applied (must die). Causally sound, LLM-free, and independent of detector internals — it survives the no-invariant engine future untouched. Validity comes first in the verdict table (a PoC that doesn't win on the buggy code is not an exploit, whatever its intent), and a patch that merely breaks the PoC's build is `patch-incompatible`, never a kill. The cost shifts to curation: each attributable bug carries an isolated fix patch plus a certification reference PoC in the training set, enforced by its CI. Scope is the found end only — the miss taxonomy (never-read / read-unsuspected / deduped / dismissed, per-bug stage ladder) stays designed, deferred past v0. PoC workspaces are read from illumina's cache behind `judge/attribute.py`'s discovery seam for v0; archival arrives with remote runners.

## D23 — Fix patches are per-bug, snapshot-applicable, bisect-identified

The counterfactual judge assumes each bug's fix is one isolated patch that applies cleanly to the pinned snapshot. Curation enforces it temporally: the pin must be an ancestor of every fix commit (all bugs present at the snapshot); when the fixing commit is uncertain, the reference PoC identifies it — replayed along first-parent history, the first commit where the PoC stops passing is the fix (git bisect with the PoC as the test). Stacked fixes are rebased onto the snapshot (`git apply --check` against the snapshot tree); a commit fixing several bugs is split into single-bug commits in the curation fork; truly inseparable bugs merge into one entry with a note. Patches apply independently to the snapshot, never cumulatively. The procedure lives in the training set's authoring methodology; this entry records the invariant the judge relies on.

## D24 — `target_subdir` rides the pointer

The subtree materialized as the audit/PoC target (`packages/contracts` for vechain, `barretenberg/sol` for honk) is layout metadata, not ground truth — it belongs on the leak-safe `CanaryPointer` so `ci/certify.sh` and the future PoC scaffold read one source of truth. Path-validated: relative, no traversal.

## D25 — `illumina-lab run`: validity gates resume and the exit code

`run` takes one experiment file end to end (plan → execute → attribute → harvest → summary). Four rules it settles:

- **The tail is resumable.** Attribution and harvest cover every execution of the spec and run before planning, so an execution that died after its beams finished is completed by the next run.
- **An invalid run re-queues.** A run that finished without a single `llm_scan` coverage record, or whose scan record carries `errored`, never measured the detector (the engine exits 0 when a provider call dies and reports the hunt as an inconclusive finding — the first live run with no provider key "finished" in under a minute). It says nothing about the detector, so dedupe must not protect it. `run` appends an `invalid` ledger event after harvest and the cell is pending again on the next run, like a failure. `attributed` annotates a run and never changes its state — a run's state is its latest *lifecycle* event.
- **A rerun is a new execution; the summary is the spec's.** Rerunning a file mints a new label and runs only the cells without a finished run (D5/D10 unchanged). The summary therefore reads facts by spec hash and shows each cell's best run across executions. When nothing is pending, no execution is minted.
- **The exit code is validity, never judgment.** 0 when every cell holds a valid run, 1 otherwise, 2 when the experiment cannot run (D16: caught/missed is a metric, not an assertion). A dry run exits 2 when something would block a real run.
- **A dirty vendor checkout blocks the run.** The spec hash names the pins; uncommitted changes in illumina or the training set would run something the hash does not name. `--allow-dirty` overrides and is recorded in the execution record.

Also: the spec hash sorts `canaries` and `wins` (the matrix treats them as sets), repeated ids are rejected, and each execution writes `artifacts/<label>/execution.json` (spec, hash, pins) so a hash in the ledger can be traced back to what was asked.

## D26 — The engine and the canary store are run inputs

`illumina-lab run` takes the illumina commit and the training-set commit as inputs: `--illumina` and `--training-set` each accept a commit, a branch, or a checkout directory. Both are part of every experiment's identity already (D10); this makes them something a run *names* instead of something the lab repo has to commit to first — the step that lets one spec be run across engine commits, which is the comparison the lab exists for.

- **Resolved once, recorded as a SHA.** A branch means its remote head at the moment of the run; only the resulting 40-hex SHA enters the spec hash, the ledger, the facts and the execution record (which also keeps what was typed). The same command on two days can therefore be two experiments — the run prints the SHAs it resolved.
- **A checkout per commit, in the workspace cache.** A named commit is checked out once, detached, under `checkouts/<repo>/<sha>/` and reused. The submodule's repository is the object source, so no second clone exists and the submodule's own checkout is never moved.
- **A venv per engine commit.** Each engine checkout runs from its own venv built from its own lockfile (`uv sync --frozen`) — D9's "locked, never mixed" now holds per commit. The lab builds the venv only for checkouts it made; a directory the operator names (and the submodule) is theirs to prepare, and the dirty-tree rule (D25) applies to it.
- **The cell carries its engine.** `RunSpec.illumina_sha` names the commit a cell must run on; the driver refuses to start on a checkout at a different commit, and harvest records the commit the engine itself reports (`run.json`'s `code`). A run whose engine reports a different commit than it was pinned to is invalid.
- **Compatibility is checked per run.** Every canary of the spec is cross-checked against the chosen engine's pack store before anything is spawned. The lab's glue still assumes an engine shape (state keys, evidence layout): an arbitrary commit can be incompatible in ways the preflight cannot see.

*Amends D9:* illumina is still a submodule, but its pin is now the **default** engine, not the only one. Removing the submodules — so that no commit of either repo is recorded in the lab at all — is a separate, later step: the real-store tripwire tests depend on them today.

## D27 — `illumina-lab score`: strict recall, read from what is recorded

`score` gives an experiment one number without running anything: it reads the facts rows, the current attribution verdicts and the canaries' bug lists, and applies a registered fitness function (`fitness/`, D4). The first is **strict recall**:

    recall = caught / (caught + missed)

- **Four states, two of them outside the fraction.** A bug is *caught* when a valid run holds a `confirmed:<bug>` verdict (any cell, any seed); *missed* when it was measured and nothing confirmed it; *not measured* when no valid, attributed run exists in its cell; *not scoreable* when it has no fix patch. The last two are reported beside the score and never counted as misses — a broken run or an uncurated bug says nothing about the detector.
- **A bug is measured by its own win.** A beam hunts one win condition, so a bug is measured only by valid runs of its canary × its `win` (a bug that names no win is measured by any). An experiment that never runs that win leaves the bug not measured.
- **Strict means a single-bug confirmation.** `confirmed-multiple` is flagged on the bug for review, not credited.
- **Seeds are repetitions.** Caught means caught in at least one; the per-seed counts are shown.
- **Incomplete experiments are scored and marked.** A score over a matrix with cells that have no valid, attributed run is printed with `INCOMPLETE`, not withheld.
- **Judged against the experiment's own ground truth.** Bugs are read from the canary store at the training-set commit of the experiment's identity (D26), not from today's default.
- **The value never sets an exit code** (D16): 0 when a score was produced, 2 when it could not be.

Fitness stays out of the experiment's identity: it is chosen when results are read. `run` prints the headline after its summary. Comparing two experiments, a detector-level metric and cost metrics are later additions to the same registry.

## D28 — Route outcomes and failure codes in the facts; the facts can be rebuilt

The detector records, for every route it checked, the verdict each deterministic step gave it. Harvest now copies those records into the facts row (`routes`), next to the failure codes the engine writes since illumina #253.

- **Harvest reads and never judges** (D4). A route is copied as the engine wrote it: its site (file, function signature, line range), `path_validated`, `grounding_status`, `repair_outcome`, `emission`, the suppression decision and the reasons. Whether a route is right, lands on a known bug, or shows a step misbehaving is for a reader of the facts to say: a control or a fitness function ([#34](https://github.com/Sunny-Goes/illumina-lab/issues/34)), never harvest.
- **"Not recorded" is not a verdict.** A field the engine did not write is `None` or empty in the facts, never `False` and never a status. A run from an engine without route outcomes has an empty list.
- **Failure codes are copied with their edition.** The row carries the engine's `failures` list, the run's `error_category`, `error_category_version` and `run.json`'s `schema_version`; the coverage facts carry `errored_category` and one compact entry per detector branch. A version of 0 means the run carries no codes. The lab does not yet act on a code: validity (D16) still reads `errored`.
- **The reader is checked against the engine.** A tripwire test has the pinned engine build and dump a route outcome, and fails when harvest leaves one of its fields unread.
- **`illumina-lab harvest` rebuilds the view.** Harvest is idempotent per run, so a row written before harvest learned a field never gains it. Because the facts are a view over the artifacts (D4, D15), the remedy is to derive them again: every run whose artifacts exist is harvested afresh, a row whose artifacts are gone is kept as it was, and the file is replaced in one step. Nothing is run or judged.

*Amends D4's "idempotent per run_id":* that still describes `run`'s own harvest. The rebuild is the one path that rewrites `facts.jsonl`, and it only ever writes what the artifacts say.

## D29 — Controls and `illumina-lab health`: did a requirement hold

A **control** is a third way of reading an experiment, beside validity (D16: did a run measure anything) and fitness (D27: how many known bugs were caught). It judges one requirement the engine is meant to meet and says nothing about bugs caught. The requirements are the engine's: `agents/requirements.md` in illumina, R1 to R15, changed only by its maintainers. A control names the id it judges.

- **Pure, registered, read from the facts.** A control is a function `ControlInput → ControlResult` in `controls/`, registered by name like a fitness function. It reads no file and runs nothing. If it needs something the facts do not hold, harvest learns to copy it (D28); if the engine does not record it, that is a change to the engine, not something reconstructed here.
- **Three answers.** `pass`, `fail`, or `no-data`. `no-data` is never shown as a pass. Every answer carries its counts.
- **Over the experiment.** A control reads the valid runs of one spec hash, under every label, and pools their routes.
- **`illumina-lab health <file | spec-hash>`** prints the answer of every control. Like `score`, its exit code says whether a report was produced (0) or could not be (2), never what the controls answered.
- **The first control is `constant-verdict`, for R2** ("a step that gives the same answer on every route is broken"). For each of the five steps a route outcome records (path validation, grounding, repair, suppression, emission) it counts the verdicts given. Two or more different verdicts: pass. One verdict over at least **3** routes: fail. One verdict over fewer routes, or none recorded: no data. A verdict the engine did not record (D28) is never counted.
- **The rule is literal, with no exceptions per step.** Repair answers `not_needed` for every route when nothing needed repair, and suppression answers "not suppressed" when nothing was refuted before; both are reported as fails. Telling an innocent constant from a broken step is the diagnosis a fail asks for. An exception inside the check would be a way of loosening it. If the innocent fails prove to be noise, the remedy is the wording of R2, upstream.
- **A fail is a reason to look, not a proof.** With a minimum of 3, a healthy step that gives its rarer verdict one time in five still shows one verdict on three routes about half the time. The minimum is small because today's experiments have one cell; it is a constant in `controls/constant_verdict.py` and is printed with every report.
- **Seen to fail on fabricated facts only.** The requirements file asks that a control has been seen to fail. This one has, in tests, on rows written by hand. No recorded run in the lab has yet proposed a route, so it has not been seen to fail, or pass, on a real one.

Not built: other controls, and the comparison of two experiments ([#34](https://github.com/Sunny-Goes/illumina-lab/issues/34), deliverable 4). The engine's failure codes (D28) are not used: the facts do not link a route to the detector branch that produced it, so there is nothing at route level to leave out, and a run whose scan was lost is already invalid.

## D30 — `illumina-lab compare`: two experiments side by side, over their common cells

`compare` prints two experiments next to each other: their cells, their score and their health. Its first use is the question a fix asks, the same experiment file on the engine commit before the fix and on the commit of the fix.

- **Nothing new is computed.** The score is the fitness function's (D27) and the health is the controls' (D29), each applied to both sides. The comparison is a view, like both.
- **Over the common cells only.** A cell is a canary × win. Both sides are scored and judged only on the cells that hold a valid run on both, so a cell lost to a provider failure on one side cannot pass for a change in the engine. The cells left out are listed with the status each side holds. Seeds are repetitions (D10): they are counted, not paired. Each side's own full numbers remain what `score` and `health` print.
- **No winner.** The report says what moved (a bug from missed to caught, a step from fail to pass) and never which side is better. With few seeds a change can be noise, and the lab has no repeated-run statistics.
- **Differences are named, never refused.** The report states everything that differs between the two identities: the engine commit, the canary store commit, any field of the spec. Comparing two models on one engine is as legitimate as comparing two engines on one spec, so nothing is rejected; a reader who wanted one difference sees whether there is more than one.
- **A change in what runs record is flagged.** When the valid runs of the two sides carry different editions of `run.json` or of the engine's failure codes (D28), the report warns that a field may not mean the same on both sides.
- **Two ways to name the pair.** Two experiments already run, each by spec hash (or a file on the default engine); or one file with `--baseline` and `--candidate`, the two engine commits. As with `score --illumina`, naming a commit checks it out under the workspace.
- **Exit code:** 0 when a comparison was produced, 2 when it could not be (D16).

Health is compared in routes, as the R2 control counts them, not as "k of N runs".

## D31 — `stop_after`: an experiment can end every beam after the detector

An experiment file may say how far each beam runs: `"stop_after": "detector"`. The beam then runs ingest and the detector, decides nothing and builds no PoC. The controls (D29) read the detector's route outcomes, so an experiment that asks only whether a detector step behaved does not have to pay for the stages after it.

- **The engine stops, not the lab.** `stop_after` is a run input of the beam in illumina: its `route_decider` sends the run straight to `finalize`, which writes `run.json` as for any other run and records `stop_after` in it. The lab passes the value through and builds no graph of its own, so a detector-only run is the beam's own detector with the beam's own inputs, and it keeps the record of the commit and the models that ran. The engine's separate detector-only graph is not used: it gives the detector no invariants and writes no `run.json`.
- **Part of the identity, when set.** The field is in the spec, so it is in the spec hash: the same canaries, wins and models with and without it are two experiments. An unset field is left out of the hash, so every whole-beam spec keeps the hash it had before the field existed.
- **An engine that cannot stop early refuses the cell.** The driver checks that the engine's `run_graph` takes `stop_after` before it starts the beam. An older engine would run the whole beam under a spec that says otherwise; the cell fails instead, with no token spent.
- **Nothing is attributed and nothing is caught.** No PoC exists, so `run` skips attribution and does not need forge. `score` reports every bug as not measured, never as missed (D27): a detector-only experiment has a health report and no recall.
- **One value.** `detector` is the only stage. Another is added when the engine can stop there.

Not built: the facts row does not copy `stop_after` from `run.json`, so nothing checks that a run stopped where its spec said.
