#!/usr/bin/env bash
# One unattended iteration of illumina's fix loop (azimo: agents/workflows/fix-loop.md).
#
#   scripts/fix-loop-iteration.sh <azimo checkout> <task file> <experiment file> [base commit]
#
# A coding agent is given one task in a fresh worktree of the engine and writes a
# fix there. This script, not the agent, then runs the experiment on each commit
# of the fix, and opens a draft PR with the agent's report, the health report of
# every side and the comparisons. Nothing is merged.
#
# The model keys and settings of the experiment come from the environment, as for
# `illumina-lab run`. They must be the ones the baseline was run with. The agent
# is started without the model keys, so it cannot start a run of its own, and it
# is given a copy of the baseline's recorded runs, not the lab.
#
# Environment:
#   FIX_LOOP_AGENT       command that reads the prompt on stdin and prints its
#                        report, run in the worktree (default: Claude Code)
#   FIX_LOOP_BUDGET_USD  spending cap of the default agent's session (default 50)
#   FIX_LOOP_SCORE       each (default): run the experiment on every commit;
#                        last: only on the final one; 0: no run and no PR
#   FIX_LOOP_MAX_RUNS    with `each`, more commits than this are scored as `last`
#                        (default 4)
#   FIX_LOOP_BASELINE    commit whose recorded runs are the baseline, when it is
#                        not the base commit. Accepted only if the two differ
#                        in nothing but agents/, docs/ and the top-level
#                        markdown files, so that both are the same engine.
#   FIX_LOOP_PR          0 to keep the branch local after scoring (default 1)
#   FIX_LOOP_OUT         where iterations are kept
#                        (default ~/.local/state/illumina-fix-loop)
set -euo pipefail

if [ $# -lt 3 ]; then
    sed -n '2,4p' "$0" >&2
    exit 2
fi

LAB=$(cd "$(dirname "$0")/.." && pwd)
AZIMO=$(cd "$1" && pwd)
TASK=$2
EXPERIMENT=$(realpath "$3")
BASE=$(git -C "$AZIMO" rev-parse "${4:-HEAD}")
SCORE=${FIX_LOOP_SCORE:-each}
WORKSPACE=${ILAB_WORKSPACE:-$LAB/runs}

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT=${FIX_LOOP_OUT:-${XDG_STATE_HOME:-$HOME/.local/state}/illumina-fix-loop}/$STAMP
INPUT=$OUT/input
WORKTREE=$OUT/azimo
BRANCH=fix-loop/$STAMP
mkdir -p "$INPUT"

say() { echo "[fix-loop $(date -u +%H:%M:%S)] $*" | tee -a "$OUT/iteration.log"; }
lab() { (cd "$LAB" && uv run illumina-lab "$@"); }
field() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$1" "$2"; }
valid_runs() { python3 -c "import json,sys; print(max(c['valid_runs'] for c in json.load(open(sys.argv[1]))['controls']))" "$1"; }
drop_worktree() { git -C "$AZIMO" worktree remove --force "$1"; }

if [ "$SCORE" != 0 ] && [ -z "${OPENAI_API_KEY:-}${ANTHROPIC_API_KEY:-}" ]; then
    echo "no model key in the environment: the fix could not be scored" >&2
    exit 2
fi
git -C "$AZIMO" cat-file -e "$BASE:$TASK" || { echo "no $TASK at $BASE" >&2; exit 2; }

say "base $BASE, branch $BRANCH, output $OUT"
git -C "$AZIMO" worktree add -q -b "$BRANCH" "$WORKTREE" "$BASE"
env | grep -E '^ILLUMINA_' | grep -viE 'key|token|secret' | sort > "$OUT/settings.env" || true

BASELINE=$(git -C "$AZIMO" rev-parse "${FIX_LOOP_BASELINE:-$BASE}")
stop_early() {
    say "stopped: $1"
    drop_worktree "$WORKTREE"
    git -C "$AZIMO" branch -q -D "$BRANCH"
    exit 1
}
if ! git -C "$AZIMO" diff --quiet "$BASELINE" "$BASE" -- . \
        ':(exclude)agents' ':(exclude)docs' ':(exclude)AGENTS.md' ':(exclude)CLAUDE.md' ':(exclude)README.md'; then
    stop_early "the engine differs between the baseline commit $BASELINE and the base $BASE"
fi
BASELINE_ENGINE=$WORKTREE
if [ "$BASELINE" != "$BASE" ]; then
    BASELINE_ENGINE=$OUT/baseline-engine
    git -C "$AZIMO" worktree add -q --detach "$BASELINE_ENGINE" "$BASELINE"
    say "the baseline is taken on $BASELINE: the same engine as the base"
fi
lab health "$EXPERIMENT" --azimo "$BASELINE_ENGINE" --json > "$INPUT/baseline.health.json"
lab health "$EXPERIMENT" --azimo "$BASELINE_ENGINE" > "$INPUT/baseline.health.txt"
if [ "$BASELINE" != "$BASE" ]; then drop_worktree "$BASELINE_ENGINE"; fi
if [ "$(valid_runs "$INPUT/baseline.health.json")" = 0 ]; then
    stop_early "the lab holds no valid run of this experiment on $BASELINE"
fi
BASE_HASH=$(field "$INPUT/baseline.health.json" spec_hash)
say "baseline is experiment $BASE_HASH"

# The agent reads a copy of what the baseline recorded, so it needs no access to the lab.
mkdir -p "$INPUT/runs" "$INPUT/engine-cache/beam" "$INPUT/engine-cache/analysis" "$INPUT/lab"
cp -r "$WORKSPACE"/artifacts/exp-"${BASE_HASH:0:8}"-* "$INPUT/runs/"
for kind in beam analysis; do
    for folder in "$WORKSPACE"/illumina-cache/"$kind"/exp-"${BASE_HASH:0:8}"-*; do
        if [ -e "$folder" ]; then cp -r "$folder" "$INPUT/engine-cache/$kind/"; fi
    done
done
cp "$EXPERIMENT" "$INPUT/lab/"
cp -r "$LAB/src/illumina_lab/controls" "$INPUT/lab/controls"

(cd "$WORKTREE" && uv sync --frozen -q)

cat > "$OUT/prompt.md" <<EOF
You are given the task in \`$TASK\`. Read \`AGENTS.md\` first, then do the task.

- You are in a worktree of illumina on branch \`$BRANCH\`, which starts at commit \`$BASE\`. Commit your fix on this branch.
- Nobody is present to answer a question, so do not end with one. Where the task says to stop and report, stop and report.
- The baseline is experiment \`$BASE_HASH\`, recorded on commit \`$BASELINE\`, which has the same engine code as your starting commit. Everything recorded about it is copied to \`$INPUT\`:
  - \`baseline.health.txt\` and \`baseline.health.json\`: the health report.
  - \`runs/\`: one folder per run, with \`state.json\` and \`driver.log\`.
  - \`engine-cache/beam/\`: the engine's evidence for each run, with \`run.json\` and the detector's files.
  - \`engine-cache/analysis/\`: the analysis results the runs cached.
  - \`lab/\`: the experiment file and the source of the lab's controls, to read.
- Work only in the worktree and in that folder. Shell commands you can run: \`git\` (not \`push\`), \`make\`, \`uv run\`, \`python3\`, and read-only tools such as \`ls\`, \`cat\`, \`grep\`, \`find\`, \`jq\`. Start each command with one of them; a command that starts with \`cd\` is refused.
EOF

default_agent() {
    claude -p --output-format json \
        --permission-mode dontAsk \
        --max-budget-usd "${FIX_LOOP_BUDGET_USD:-50}" \
        --add-dir "$INPUT" \
        --allowedTools Read Edit Write Glob Grep \
            "Bash(git status:*)" "Bash(git diff:*)" "Bash(git log:*)" "Bash(git show:*)" \
            "Bash(git add:*)" "Bash(git commit:*)" "Bash(git grep:*)" "Bash(git restore:*)" \
            "Bash(git stash:*)" "Bash(git blame:*)" "Bash(git rev-parse:*)" \
            "Bash(make:*)" "Bash(uv run:*)" "Bash(python3:*)" \
            "Bash(ls:*)" "Bash(cat:*)" "Bash(head:*)" "Bash(tail:*)" "Bash(wc:*)" \
            "Bash(grep:*)" "Bash(find:*)" "Bash(jq:*)" "Bash(sort:*)" "Bash(uniq:*)" \
        > "$OUT/agent.json"
    field "$OUT/agent.json" result
}

say "agent started"
AGENT_STATUS=0
(
    cd "$WORKTREE"
    unset OPENAI_API_KEY OPENAI_BASE_URL ANTHROPIC_API_KEY LANGSMITH_API_KEY
    if [ -n "${FIX_LOOP_AGENT:-}" ]; then
        bash -c "$FIX_LOOP_AGENT"
    else
        default_agent
    fi
) < "$OUT/prompt.md" > "$OUT/report.md" 2> "$OUT/agent.stderr" || AGENT_STATUS=$?
say "agent ended with status $AGENT_STATUS; its report is $OUT/report.md"

FIX=$(git -C "$WORKTREE" rev-parse HEAD)
if [ "$FIX" = "$BASE" ]; then
    say "stopped: the agent committed no fix"
    drop_worktree "$WORKTREE"
    git -C "$AZIMO" branch -q -D "$BRANCH"
    exit 0
fi
if [ -n "$(git -C "$WORKTREE" status --porcelain --untracked-files=no)" ]; then
    say "stopped: the worktree has uncommitted changes, so commit $FIX is not what the agent left"
    exit 1
fi
git -C "$WORKTREE" log --stat "$BASE..$FIX" > "$OUT/fix.log"
mapfile -t COMMITS < <(git -C "$WORKTREE" rev-list --reverse "$BASE..$FIX")
say "fix $FIX, ${#COMMITS[@]} commit(s)"

if [ "$SCORE" = 0 ]; then
    say "stopped before scoring (FIX_LOOP_SCORE=0); the branch is $BRANCH in $WORKTREE"
    exit 0
fi
if [ "$SCORE" = last ] || [ "${#COMMITS[@]}" -gt "${FIX_LOOP_MAX_RUNS:-4}" ]; then
    COMMITS=("$FIX")
fi

# Each commit is scored in a second worktree, so the agent's branch is left as it was.
SCORING=$OUT/scoring
git -C "$AZIMO" worktree add -q --detach "$SCORING" "$BASE"
SCORED=0
for commit in "${COMMITS[@]}"; do
    short=${commit:0:7}
    say "scoring $short: running the experiment"
    git -C "$SCORING" checkout -q --detach "$commit"
    (cd "$SCORING" && uv sync --frozen -q)
    lab run "$EXPERIMENT" --azimo "$SCORING" > "$OUT/$short.run.log" 2>&1 || say "the run command failed; see $OUT/$short.run.log"
    lab health "$EXPERIMENT" --azimo "$SCORING" --json > "$OUT/$short.health.json"
    lab health "$EXPERIMENT" --azimo "$SCORING" > "$OUT/$short.health.txt"
    if [ "$(valid_runs "$OUT/$short.health.json")" = 0 ]; then
        say "$short: the run is not valid, so this commit has no score"
        continue
    fi
    lab compare "$BASE_HASH" "$(field "$OUT/$short.health.json" spec_hash)" > "$OUT/$short.compare.txt" || say "$short: no comparison"
    SCORED=$((SCORED + 1))
done
drop_worktree "$SCORING"
say "scored $SCORED of ${#COMMITS[@]} commit(s)"

if [ "${FIX_LOOP_PR:-1}" != 1 ]; then
    say "done without a PR; the branch is $BRANCH in $WORKTREE"
    exit 0
fi

fence='```'
{
    echo "This draft was produced by one unattended iteration of the fix loop (\`agents/workflows/fix-loop.md\`). A coding agent wrote the fix; a script in illumina-lab ran the experiment and wrote this description. Nobody has reviewed either."
    echo
    echo "- Task: \`$TASK\`"
    echo "- Experiment: \`$(basename "$EXPERIMENT")\`"
    echo "- Base of the fix: illumina \`${BASE:0:7}\`"
    echo "- Baseline: experiment \`$BASE_HASH\`, recorded on illumina \`${BASELINE:0:7}\`. Where that is not the base, the two commits were checked to differ in nothing the engine uses."
    echo "- Scored: $SCORED of ${#COMMITS[@]} commit(s). Each side is the recorded runs of the experiment on one commit; with one seed that is one run, a smoke result."
    echo
    echo "## Health, baseline"
    echo
    echo "$fence"; cat "$INPUT/baseline.health.txt"; echo "$fence"
    for commit in "${COMMITS[@]}"; do
        short=${commit:0:7}
        echo
        echo "## Health, \`$short\`: $(git -C "$WORKTREE" log -1 --format=%s "$commit")"
        echo
        echo "$fence"; cat "$OUT/$short.health.txt"; echo "$fence"
        if [ -s "$OUT/$short.compare.txt" ]; then
            echo
            echo "<details><summary>Comparison with the baseline</summary>"
            echo
            echo "$fence"; cat "$OUT/$short.compare.txt"; echo "$fence"
            echo
            echo "</details>"
        fi
    done
    echo
    echo "## Settings of the runs, from the environment"
    echo
    echo "$fence"; cat "$OUT/settings.env"; echo "$fence"
    echo
    echo "## The agent's report"
    echo
    cat "$OUT/report.md"
} | sed -e "s#$INPUT#<baseline>#g" -e "s#$OUT#<iteration>#g" -e "s#$HOME#~#g" > "$OUT/pr.md"

git -C "$WORKTREE" push -q -u origin "$BRANCH"
TITLE=$(git -C "$WORKTREE" log -1 --format=%s "${COMMITS[0]}")
PR_BASE=${FIX_LOOP_PR_BASE:-$(git -C "$AZIMO" symbolic-ref --short refs/remotes/origin/HEAD | sed 's#^origin/##')}
(cd "$WORKTREE" && gh pr create --draft --base "$PR_BASE" --head "$BRANCH" --title "$TITLE" --body-file "$OUT/pr.md") | tee -a "$OUT/iteration.log"
say "done"
