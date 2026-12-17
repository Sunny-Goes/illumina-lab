#!/usr/bin/env bash
# One unattended iteration of illumina's fix loop (azimo: agents/workflows/fix-loop.md).
#
#   scripts/fix-loop-iteration.sh <azimo checkout> <task file> <experiment file> [base commit]
#
# A coding agent is given one task in a fresh worktree of the engine and writes a
# fix there. This script, not the agent, then runs the experiment on the fix and
# saves the health report of both sides and their comparison. Nothing is pushed.
#
# The model keys and settings of the experiment come from the environment, as for
# `illumina-lab run`. They must be the ones the baseline was run with. The agent
# is started without the model keys, so it cannot start a run of its own.
#
# Environment:
#   FIX_LOOP_AGENT       command that reads the prompt on stdin and prints its
#                        report, run in the worktree (default: Claude Code)
#   FIX_LOOP_BUDGET_USD  spending cap of the default agent's session (default 20)
#   FIX_LOOP_SCORE       0 to stop after the agent, without the paid run (default 1)
#   FIX_LOOP_OUT         where iterations are kept (default <lab>/runs/fix-loop)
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
SCORE=${FIX_LOOP_SCORE:-1}

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT=${FIX_LOOP_OUT:-$LAB/runs/fix-loop}/$STAMP
WORKTREE=$OUT/azimo
BRANCH=fix-loop/$STAMP
mkdir -p "$OUT"

say() { echo "[fix-loop $(date -u +%H:%M:%S)] $*" | tee -a "$OUT/iteration.log"; }
lab() { (cd "$LAB" && uv run illumina-lab "$@"); }
field() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$1" "$2"; }

if [ "$SCORE" = 1 ] && [ -z "${OPENAI_API_KEY:-}${ANTHROPIC_API_KEY:-}" ]; then
    echo "no model key in the environment: the fix could not be scored" >&2
    exit 2
fi
git -C "$AZIMO" cat-file -e "$BASE:$TASK" || { echo "no $TASK at $BASE" >&2; exit 2; }

say "base $BASE, branch $BRANCH, output $OUT"
git -C "$AZIMO" worktree add -q -b "$BRANCH" "$WORKTREE" "$BASE"
env | grep -E '^ILLUMINA_' | grep -viE 'key|token|secret' | sort > "$OUT/settings.env" || true

valid_runs() { python3 -c "import json,sys; print(max(c['valid_runs'] for c in json.load(open(sys.argv[1]))['controls']))" "$1"; }

lab health "$EXPERIMENT" --azimo "$WORKTREE" --json > "$OUT/baseline.health.json"
if [ "$(valid_runs "$OUT/baseline.health.json")" = 0 ]; then
    say "stopped: the lab holds no valid run of this experiment on $BASE"
    exit 1
fi
lab health "$EXPERIMENT" --azimo "$WORKTREE" > "$OUT/baseline.health.txt"
BASE_HASH=$(field "$OUT/baseline.health.json" spec_hash)
say "baseline is experiment $BASE_HASH"

(cd "$WORKTREE" && uv sync --frozen -q)

cat > "$OUT/prompt.md" <<EOF
You are given the task in \`$TASK\`. Read \`AGENTS.md\` first, then do the task.

- You are in a worktree of illumina on branch \`$BRANCH\`, which starts at commit \`$BASE\`. Commit your fix on this branch.
- The lab checkout is \`$LAB\`. Use it read-only.
- The baseline is experiment \`$BASE_HASH\`. Its health report is in \`$OUT/baseline.health.txt\` and \`$OUT/baseline.health.json\`.
- The recorded runs of the baseline are under \`$LAB/runs/artifacts/exp-${BASE_HASH:0:8}-*/\`: one folder per run, with \`state.json\` and \`driver.log\`. The \`run.json\` of each run is under \`$LAB/runs/illumina-cache/beam/exp-${BASE_HASH:0:8}-*/\`.
- Nobody is present to answer a question. Where the task says to stop and report, stop and report.
EOF

default_agent() {
    claude -p --output-format json \
        --permission-mode dontAsk \
        --max-budget-usd "${FIX_LOOP_BUDGET_USD:-20}" \
        --add-dir "$LAB" "$OUT" \
        --allowedTools Read Edit Write Glob Grep \
            "Bash(git status:*)" "Bash(git diff:*)" "Bash(git log:*)" "Bash(git show:*)" \
            "Bash(git add:*)" "Bash(git commit:*)" "Bash(git grep:*)" \
            "Bash(make:*)" "Bash(uv run:*)" "Bash(ls:*)" "Bash(wc:*)" \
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
    exit 0
fi
if [ -n "$(git -C "$WORKTREE" status --porcelain --untracked-files=no)" ]; then
    say "stopped: the worktree has uncommitted changes, so commit $FIX is not what the agent left"
    exit 1
fi
git -C "$WORKTREE" log --stat "$BASE..$FIX" > "$OUT/fix.log"
say "fix $FIX"

if [ "$SCORE" != 1 ]; then
    say "stopped before scoring (FIX_LOOP_SCORE=$SCORE)"
    exit 0
fi

say "scoring: running the experiment on the fix"
lab run "$EXPERIMENT" --azimo "$WORKTREE" > "$OUT/run.log" 2>&1 || say "the run command failed; see $OUT/run.log"
lab health "$EXPERIMENT" --azimo "$WORKTREE" --json > "$OUT/fix.health.json"
if [ "$(valid_runs "$OUT/fix.health.json")" = 0 ]; then
    say "stopped: the run on the fix is not valid; see $OUT/run.log"
    exit 1
fi
lab health "$EXPERIMENT" --azimo "$WORKTREE" > "$OUT/fix.health.txt"
FIX_HASH=$(field "$OUT/fix.health.json" spec_hash)
lab compare "$BASE_HASH" "$FIX_HASH" > "$OUT/compare.txt" || say "no comparison; see $OUT/compare.txt"
say "done: baseline $BASE_HASH, fix $FIX_HASH, comparison in $OUT/compare.txt"
