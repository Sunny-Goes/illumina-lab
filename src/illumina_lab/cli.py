"""The ``illumina-lab`` console script (D17).

Subcommands dispatch to their own argparse mains, so each owns its flags and
``<subcommand> --help`` output:

- ``run``            — run one experiment file end to end: plan, execute the pending cells, attribute,
                       harvest, summarise (``--dry-run`` prints the plan);
- ``score``          — score one experiment from what is already recorded (strict recall: bugs caught
                       over bugs the lab can judge); no beams, no replays;
- ``health``         — say whether the engine behaved as designed in one experiment: one answer per
                       control, each judging one stated requirement, from what is already recorded;
- ``compare``        — two experiments side by side, the same experiment on two engine commits for
                       instance: cells, score and health over the cells valid on both sides;
- ``harvest``        — re-derive facts.jsonl from the artifacts already recorded, so rows written
                       before harvest learned a field gain it; runs and judges nothing;
- ``replay``         — replay a persisted PoC workspace on a scratch copy, optionally patched;
- ``counterfactual`` — replay the same PoC on the vulnerable and the fixed target and print
                       the pair verdict (confirmed / not-specific / not-a-valid-exploit /
                       patch-incompatible / error);
- ``attribute``      — judge PoCs against a canary's fix-carrying bugs: one run dir, or a whole
                       execution with ``--label`` (``--dry-run`` prints the plan);
- ``certify``        — pre-beam health gate: prove a canary's ground truth still holds before
                       spending tokens on beams (the store's own certification harness).
"""

from __future__ import annotations

import sys

from illumina_lab import compare, facts, health, score
from illumina_lab.canaries import certify
from illumina_lab.judge import attribute, counterfactual, replay
from illumina_lab.orchestrator import run

_COMMANDS = {"run": run.main, "score": score.main, "health": health.main, "compare": compare.main, "harvest": facts.main, "replay": replay.main, "counterfactual": counterfactual.main, "attribute": attribute.main, "certify": certify.main}


def main(argv: list[str] | None = None) -> int:
    """Dispatch to a subcommand; print usage on no/unknown input."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in _COMMANDS:
        return _COMMANDS[argv[0]](argv[1:])
    print(__doc__)
    return 0 if argv and argv[0] in ("-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(main())
