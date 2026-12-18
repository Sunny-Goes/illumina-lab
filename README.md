# illumina-lab

An evaluation and experimentation harness for [illumina](https://github.com/Sunny-Goes/illumina) — the playground for the autoresearch loop.

illumina audits smart-contract codebases by casting **beams** (one run = one pack × one win condition). illumina-lab answers: *how well does it do that, and does a change make it better?* It runs beams against **canaries** — codebases pinned at a commit where known, real bugs (from published audits and Immunefi programs) are provably present — harvests each run into a facts layer, and scores experiments with pluggable fitness functions. The long-run goal is an autoresearch loop: an external optimizer proposes illumina changes, the lab measures them.

## The loop

```
registry ─► forge ─► orchestrator ─► harvest ─► judge ─► fitness
(canaries)  (packs)  (run matrix:    (facts)    (ground  (pluggable:
                      canary × win              truth     strict recall →
                      × seed)                   join)     cost, exploration)
                                                          ▲
                    optimizer (separate repo) ────────────┘
                    reads facts, patches illumina, re-measures
```

## Core vocabulary

- **canary** — a codebase pinned at a snapshot commit with known, documented bugs (the ground truth).
- **beam** — one illumina run: one pack × one win condition.
- **run matrix** — canary × win × seed; the lab's unit of experiment.
- **facts** — append-only per-run measurements (findings, coverage, tokens, cost, …). Fixed schema.
- **fitness** — a pluggable pure function over facts. Minimal fitness: strict recall on planted bugs.
- **folds** — train/eval/test split over canaries, always by codebase, never by bug.

## Key decisions

The full register with rationale lives in [docs/decisions.md](docs/decisions.md). Highlights:

- Historical bugs from published audits over seeded bugs; snapshots are validated so all ground-truth bugs provably coexist at the pinned commit.
- Facts and fitness are separate layers — adding a metric never requires re-running experiments.
- A bug counts as caught when a PoC is counterfactually attributed to it: the PoC wins on the vulnerable snapshot and dies with that bug's fix applied (D22).
- Ground truth is kept out of the detector's reach by a type boundary: execution stages only ever see a canary's pointer (id, pack, target, snapshot), never its bug list (D20). The leak validators described in D8 are not built yet.
- illumina runs pinned as a submodule, in its own locked venv, one subprocess per beam.
- Observability improvements go upstream into illumina ([#172](https://github.com/Sunny-Goes/illumina/issues/172)), not into lab workarounds.
- The optimizer is a separate repo behind a three-part contract (experiment API, workspace + editable surface, fitness); [harness2](https://github.com/Sunny-Goes/harness2) is a candidate citizen.

## Development setup

```bash
git clone --recurse-submodules https://github.com/Sunny-Goes/illumina-lab.git
```

illumina (the engine under test) is a submodule at `vendor/illumina`: **a pinned pointer, not a copy**. This repo commits only a gitlink (illumina's URL + a recorded commit SHA); illumina's files never enter this repo's history — `--recurse-submodules` fetches them from illumina's own repo at exactly that commit. Moving the pin is `git -C vendor/illumina checkout <sha-or-branch>` plus committing the new gitlink. The pin moves forward as engine work lands (it needs at least illumina [#174](https://github.com/Sunny-Goes/illumina/pull/174), the `run_graph(run_id=…)` support the runner uses); `git submodule status` shows where it is. The training set is pinned the same way at `vendor/illumina-training-set`.

### The two venvs

Two Python environments, never mixed (D9):

- **The engine's**: `cd vendor/illumina && uv sync` → `vendor/illumina/.venv`, locked by illumina's own `uv.lock`. Nothing is ever installed into it beyond that lockfile — the engine under test runs in a byte-predictable environment.
- **The lab's**: `uv sync` at the lab root → `.venv`, holding the lab's code and dev tools only.

When the lab launches a beam, the subprocess runs *illumina's* interpreter (`vendor/illumina/.venv/bin/python`) and sees the lab's code through `PYTHONPATH=<repo>/src` set at spawn — so the driver shares the lab's schemas without installing anything into the engine's environment.

## Running an experiment

An experiment is a JSON file naming a run matrix (`canaries` × `wins` × `seeds`, plus optional `models` and `stop_after`):

```bash
uv run illumina-lab run experiments/honk-smoke.json --dry-run   # identity, plan, and anything blocking a real run
uv run illumina-lab run experiments/honk-smoke.json             # run the pending cells, attribute, harvest, summarise
```

By default the engine and the canaries are the submodule pins. `--illumina` and `--training-set` name others for one run — a commit, a branch (its remote head now), or a checkout directory:

```bash
uv run illumina-lab run experiments/honk-smoke.json --illumina master --training-set main --dry-run
uv run illumina-lab run experiments/honk-smoke.json --illumina <sha>          # checked out and given its own venv on first use
```

`--azimo` remains a compatibility alias. Pre-rename workspaces, cached checkouts and spec hashes remain valid; newly written artifacts use `illumina_sha` and `illumina_source`.

With `"stop_after": "detector"` in the file, every beam ends after the detector: no decider, no PoC and nothing to attribute. Such an experiment has a health report and no recall. It needs an engine that knows the input.

Scoring reads what is already recorded and runs nothing:

```bash
uv run illumina-lab score experiments/honk-smoke.json     # or: illumina-lab score <spec-hash>
```

Health is a separate question from the score: did the engine behave as designed in those runs?

```bash
uv run illumina-lab health experiments/honk-smoke.json    # or: illumina-lab health <spec-hash>
```

It prints one answer per control. A control judges one requirement from illumina's `agents/requirements.md` on the recorded runs and answers pass, fail or no data. The first, for R2, fails when a deterministic step gave the same verdict for every route (three routes or more). A fail is a reason to look at the step, not proof that it is broken.

To see what a change to the engine did, compare the same experiment on two engine commits:

```bash
uv run illumina-lab compare <baseline-spec-hash> <candidate-spec-hash>
uv run illumina-lab compare experiments/honk-smoke.json --baseline <commit> --candidate <commit>
```

It shows the score and the health of both sides over the cells that are valid on both, lists the cells left out, and names everything that differs between the two. It reports what moved and does not say which side is better.

If harvest has learned a field since a run was recorded, `uv run illumina-lab harvest` derives `facts.jsonl` again from the stored artifacts, so older rows gain it. It runs and judges nothing.

Strict recall is bugs caught over bugs caught plus missed. A bug is caught when a PoC wins on the vulnerable code and dies with that bug's fix applied; bugs without a fix patch, and bugs whose cell has no valid run, are listed separately and never counted as misses.

A real run needs the engine venv (`cd vendor/illumina && uv sync`), a provider key, and forge for attribution (or `--no-attribute`); it spends tokens. Rerunning the same file retries only the cells that have no valid run yet. The exit code says whether every cell holds a valid run — never whether a bug was caught.

## Status & roadmap

v0 underway — the pipeline runs end to end behind `illumina-lab run` and is scored by `illumina-lab score`; the miss taxonomy is next. No real run has yet produced a PoC, so no real score exists. See [docs/roadmap.md](docs/roadmap.md) for full milestone definitions and [docs/plans/v0.md](docs/plans/v0.md) for the PR plan.

| milestone | goal |
| --- | --- |
| v0 | walking skeleton on honk: 1 canary × 1 win × 1 seed → facts + strict recall |
| v1 | real canaries + judge: training-set repo, plether curation, forge, failure taxonomy |
| v2 | scale + stage isolation: N canaries, full win tables, replay loops, remote runner |
| v3 | autoresearch boundary: experiment API, acceptance gate, optimizer integration |

## Related repos

- [Sunny-Goes/illumina](https://github.com/Sunny-Goes/illumina) — illumina, the engine under test (pinned submodule).
- [Sunny-Goes/illumina-training-set](https://github.com/Sunny-Goes/illumina-training-set) — the curated canaries (pinned submodule).
