"""The orchestrator — turns experiments into runs and keeps the books.

``matrix`` expands an ExperimentSpec into the run matrix and validates it
against the stores; ``ledger`` records every run event; ``runner`` launches and
resolves single beams; ``run`` chains the whole pipeline behind ``illumina-lab run``
and holds the pool that caps concurrency. Folds — train/eval/test by codebase
namespace (D21) — are not built yet.
"""
