"""Run-input checkouts — resolution over a real throwaway git repo (offline: its own origin is a local path)."""

import os
import subprocess
from pathlib import Path

import pytest

from illumina_lab import illumina_interface, sources, workspace
from illumina_lab.canaries import loader


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An 'upstream' with two commits on main and a clone of it standing in for the submodule."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q", "-b", "main")
    (upstream / "f.txt").write_text("one\n")
    _git(upstream, "add", "f.txt")
    _git(upstream, "commit", "-q", "-m", "one")
    first = _git(upstream, "rev-parse", "HEAD")
    clone = tmp_path / "vendor-illumina"
    subprocess.run(["git", "clone", "-q", str(upstream), str(clone)], check=True)
    (upstream / "f.txt").write_text("two\n")
    _git(upstream, "commit", "-q", "-am", "two")  # the clone has not fetched this yet
    second = _git(upstream, "rev-parse", "HEAD")
    monkeypatch.setenv(workspace.ENV_VAR, str(tmp_path / "ws"))
    monkeypatch.setattr(sources, "source_repo", lambda name: clone)
    monkeypatch.setattr(illumina_interface, "root", lambda: clone)
    return {"upstream": upstream, "clone": clone, "first": first, "second": second}


def test_nothing_named_is_the_default_checkout(repo):
    c = sources.resolve("illumina", None)
    assert c.root == repo["clone"] and c.sha == repo["first"] and not c.managed and c.source == ""


def test_a_directory_is_used_as_it_stands(repo):
    c = sources.resolve("illumina", str(repo["upstream"]))
    assert c.root == repo["upstream"].resolve() and c.sha == repo["second"] and not c.managed


def test_a_known_commit_is_checked_out_once_into_the_cache(repo):
    c = sources.resolve("illumina", repo["first"])
    assert c.managed and c.sha == repo["first"] and c.root == workspace.checkout_dir("illumina", repo["first"])
    assert (c.root / "f.txt").read_text() == "one\n"
    assert sources.resolve("illumina", repo["first"]).root == c.root  # reused, not re-made
    assert _git(repo["clone"], "rev-parse", "HEAD") == repo["first"]  # the source checkout is untouched
    assert _git(repo["clone"], "status", "--porcelain") == ""


def test_pre_rename_repo_name_and_cache_are_reused(repo):
    legacy = workspace.checkout_dir("azimo", repo["first"])
    legacy.parent.mkdir(parents=True)
    _git(repo["clone"], "worktree", "add", "--detach", str(legacy), repo["first"])
    checkout = sources.resolve("azimo", repo["first"])
    assert checkout.name == "illumina" and checkout.root == legacy and checkout.sha == repo["first"]
    assert sources.resolve("illumina", repo["first"]).root == legacy


def test_a_branch_means_its_remote_head_now(repo):
    c = sources.resolve("illumina", "main")  # the clone's own main is stale; the fetch finds the new head
    assert c.sha == repo["second"] and (c.root / "f.txt").read_text() == "two\n" and c.source == "main"


def test_a_commit_not_fetched_yet_is_fetched(repo):
    assert sources.resolve("illumina", repo["second"]).sha == repo["second"]


def test_an_unknown_ref_fails_naming_the_repo(repo):
    with pytest.raises(sources.SourceError, match="illumina: 'no-such-thing' is not a directory"):
        sources.resolve("illumina", "no-such-thing")
    with pytest.raises(sources.SourceError, match="unknown repo"):
        sources.resolve("elsewhere", None)


def test_a_tampered_cache_entry_is_refused(repo):
    c = sources.resolve("illumina", repo["first"])
    _git(repo["clone"], "fetch", "-q", "origin")
    _git(c.root, "checkout", "-q", "--detach", repo["second"])
    with pytest.raises(sources.SourceError, match="is not at"):
        sources.resolve("illumina", repo["first"])


def test_the_venv_is_built_only_for_checkouts_the_lab_made(repo, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("cwd")))
        python = Path(kwargs["cwd"]) / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    managed = sources.resolve("illumina", repo["first"])
    monkeypatch.setattr(sources.subprocess, "run", fake_run)
    sources.ensure_engine_venv(sources.Checkout("illumina", repo["clone"], repo["first"], "", managed=False), out=lambda s: None)
    assert calls == []  # the operator's checkout is never installed into
    sources.ensure_engine_venv(managed, out=lambda s: None)
    sources.ensure_engine_venv(managed, out=lambda s: None)  # already built: nothing to do
    assert calls == [(["uv", "sync", "--frozen"], managed.root)]


def test_a_failed_venv_build_is_an_error(repo, monkeypatch):
    managed = sources.resolve("illumina", repo["first"])
    monkeypatch.setattr(sources.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "lock mismatch"))
    with pytest.raises(sources.SourceError, match="lock mismatch"):
        sources.ensure_engine_venv(managed, out=lambda s: None)


def test_activated_sets_and_restores_both_roots(repo, tmp_path, monkeypatch):
    monkeypatch.delenv(illumina_interface.ENV_VAR, raising=False)
    monkeypatch.setenv(loader.ENV_VAR, "/previous/store")
    engine = sources.Checkout("illumina", tmp_path / "e", "a" * 40, "", False)
    store = sources.Checkout("training-set", tmp_path / "s", "b" * 40, "", False)
    with sources.activated(engine, store):
        assert os.environ[illumina_interface.ENV_VAR] == str(tmp_path / "e") and os.environ[loader.ENV_VAR] == str(tmp_path / "s")
    assert illumina_interface.ENV_VAR not in os.environ and os.environ[loader.ENV_VAR] == "/previous/store"


def test_the_engine_root_follows_the_env(tmp_path, monkeypatch):
    monkeypatch.setenv(illumina_interface.ENV_VAR, str(tmp_path))
    assert illumina_interface.root() == tmp_path and illumina_interface.store() == tmp_path / "store"
    monkeypatch.delenv(illumina_interface.ENV_VAR)
    assert illumina_interface.root().name == "illumina"
