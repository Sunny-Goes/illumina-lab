"""Engine and canary-store checkouts as run inputs (D26).

An experiment's identity is {spec, illumina commit, training-set commit} (D10). This module
turns what the operator names for each repo into a concrete checkout on disk:

- nothing            → the default checkout: ``$ILAB_ENGINE`` / ``$ILAB_CANARY_STORE`` when
                       set, else the submodule under ``vendor/`` at its pin;
- a directory        → that checkout, as it stands (a development tree; the dirty rule applies);
- a commit or branch → a detached checkout of that commit in the workspace cache
                       (``checkouts/<repo>/<sha>/``), made once and reused. A branch is
                       resolved to its remote head *now*; only the SHA is recorded.

The submodule's repository is the object source for commits and branches — it already
holds the history and the remote — so no second clone is needed. Checkouts made here are
git worktrees of it, never modified after creation.

Each engine checkout runs from its own venv, built from its own lockfile (D9: locked,
never mixed, now per commit). The lab builds the venv of a checkout *it* made; a
checkout the operator points at (the submodule, a path) is theirs to prepare.

``activated`` makes the chosen pair the process's — and so every beam's — engine and
canary store, through the same two environment variables the rest of the lab reads.
"""

from __future__ import annotations

import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from illumina_lab import illumina_interface, workspace
from illumina_lab.canaries import loader

#: The repos a run takes as inputs → their submodule directory under ``vendor/``.
REPOS = {"illumina": "illumina", "training-set": "illumina-training-set"}
_ALIASES = {"azimo": "illumina"}

_SHA = re.compile(r"[0-9a-f]{40}")


def _canonical_name(name: str) -> str:
    """Resolve pre-rename repository names without changing public checkout identities."""
    return _ALIASES.get(name, name)


class SourceError(Exception):
    """A requested engine or canary-store checkout cannot be produced — names the repo and the input."""


@dataclass(frozen=True)
class Checkout:
    """One repo at one commit, on disk."""

    name: str  # "illumina" or "training-set"
    root: Path
    sha: str
    source: str  # what was asked for: "" (the default), a path, or a commit/branch
    managed: bool  # made by the lab in the workspace cache (clean by construction)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _default_root(name: str) -> Path:
    """Return the default checkout of a repo: the env override when set, else the submodule."""
    return illumina_interface.root() if name == "illumina" else loader.store_root()


def source_repo(name: str) -> Path:
    """Return the repository commits and branches are taken from: the submodule under ``vendor/``."""
    name = _canonical_name(name)
    repo = Path(__file__).resolve().parents[2] / "vendor" / REPOS[name]
    if _git(repo, "rev-parse", "--git-dir").returncode != 0:
        raise SourceError(f"{name}: no git checkout at {repo} to take commits from — git submodule update --init")
    return repo


def resolve_sha(name: str, ref: str) -> str:
    """Resolve a commit or branch of a repo to a full SHA, fetching when it is not a known commit.

    A full SHA already in the object store resolves offline. Anything else — a branch,
    a short SHA, a commit not fetched yet — triggers one fetch first, so a branch means
    its remote head as of now.
    """
    name = _canonical_name(name)
    repo = source_repo(name)
    known = _SHA.fullmatch(ref) and _git(repo, "cat-file", "-e", f"{ref}^{{commit}}").returncode == 0
    if not known:
        fetched = _git(repo, "fetch", "--quiet", "origin")
        if fetched.returncode != 0 and not _SHA.fullmatch(ref):
            raise SourceError(f"{name}: could not fetch to resolve {ref!r}: {fetched.stderr.strip()[-300:]}")
    for candidate in (f"origin/{ref}", ref):
        proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}")
        if proc.returncode == 0:
            return proc.stdout.strip()
    raise SourceError(f"{name}: {ref!r} is not a directory, nor a commit or branch of {repo}")


def resolve(name: str, source: str | None) -> Checkout:
    """Turn one run input into a checkout on disk: the default, a directory, or a commit/branch."""
    name = _canonical_name(name)
    if name not in REPOS:
        raise SourceError(f"unknown repo {name!r}; known: {', '.join(REPOS)}")
    source = (source or "").strip()
    if not source:
        root = _default_root(name)
        return Checkout(name=name, root=root, sha=illumina_interface.pin_sha(root), source="", managed=False)
    as_path = Path(source).expanduser()
    if as_path.is_dir():
        root = as_path.resolve()
        return Checkout(name=name, root=root, sha=illumina_interface.pin_sha(root), source=source, managed=False)
    sha = resolve_sha(name, source)
    return Checkout(name=name, root=_materialize(name, sha), sha=sha, source=source, managed=True)


def at(name: str, sha: str) -> Checkout:
    """Return a checkout of a repo at exactly this commit — the default one when it already is there.

    For readers that know the SHA an experiment was run on (a score, a report): no new
    checkout is made when the default checkout sits at that commit.
    """
    default = resolve(name, None)
    return default if default.sha == sha else resolve(name, sha)


def _materialize(name: str, sha: str) -> Path:
    """Return the cached checkout of one commit, creating it (a detached worktree) on first use."""
    root = workspace.checkout_dir(name, sha)
    legacy = workspace.checkout_dir("azimo", sha) if name == "illumina" else None
    if legacy is not None and legacy.is_dir() and not root.is_dir():
        root = legacy
    if root.is_dir():
        head = _git(root, "rev-parse", "HEAD")
        if head.returncode == 0 and head.stdout.strip() == sha:
            return root
        raise SourceError(f"{name}: the cached checkout at {root} is not at {sha[:12]} — delete it and rerun")
    repo = source_repo(name)
    root.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "prune")  # forget a checkout whose directory was deleted by hand
    made = _git(repo, "worktree", "add", "--detach", str(root), sha)
    if made.returncode != 0:
        raise SourceError(f"{name}: could not check out {sha[:12]} into {root}: {made.stderr.strip()[-300:]}")
    return root


def engine_python(engine: Checkout) -> Path:
    """Return the interpreter of an engine checkout's own venv."""
    return engine.root / ".venv" / "bin" / "python"


def ensure_engine_venv(engine: Checkout, out: Callable[[str], None] = print) -> None:
    """Build a lab-made engine checkout's venv from its own lockfile, once (D9, per commit).

    Only for checkouts the lab made: an operator's checkout is never installed into.
    """
    if engine_python(engine).is_file() or not engine.managed:
        return
    out(f"building the engine venv for illumina {engine.sha[:12]} (first use of this commit; uv sync --frozen)…")
    try:
        proc = subprocess.run(["uv", "sync", "--frozen"], cwd=engine.root, capture_output=True, text=True)
    except FileNotFoundError:
        raise SourceError("illumina: uv is not on PATH — it is needed to build an engine checkout's venv") from None
    if proc.returncode != 0 or not engine_python(engine).is_file():
        raise SourceError(f"illumina: building the venv of {engine.root} failed:\n{(proc.stderr or proc.stdout).strip()[-800:]}")


@contextmanager
def activated(engine: Checkout, store: Checkout) -> Iterator[None]:
    """Make this pair the process's engine and canary store for the duration (child beams inherit it)."""
    names = {illumina_interface.ENV_VAR: str(engine.root), loader.ENV_VAR: str(store.root)}
    before = {k: os.environ.get(k) for k in names}
    os.environ.update(names)
    try:
        yield
    finally:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
