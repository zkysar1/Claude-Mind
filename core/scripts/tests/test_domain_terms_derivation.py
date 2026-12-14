"""test_domain_terms_derivation.py -- the blocklist names no deployment; registry ids are derived at run time.

g-115-10427 (umbrella g-115-13016, owner directive 2026-10-21): the shipped blocklist used to list the peer
deployments' ids, so the framework tier named exactly what it was meant to keep out. The ids now come from
core/config/environments/*.yaml when a check runs (core/scripts/_domain_terms.py), and every consumer reads
the effective list. Synthetic projects prove the derivation (positive control); the real tree proves the
shipped file holds no registry id.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
import _domain_terms as dt  # noqa: E402


def _project(tmp_path: Path, name: str, ids, static: str = "alpha-term\npeer-one\n# comment\n") -> Path:
    root = tmp_path / name
    (root / "core" / "config" / "environments").mkdir(parents=True)
    (root / "core" / "config" / "domain-term-blocklist.txt").write_text(static, encoding="utf-8")
    for i in ids:
        (root / "core" / "config" / "environments" / f"{i}.yaml").write_text(
            f"environment_id: {i}\nbackend: local\n", encoding="utf-8")
    return root


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_peers_are_derived_and_the_generic_entry_and_self_are_not(tmp_path, monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    root = _project(tmp_path, "self-env", ["self-env", "peer-one", "peer-two", "local"])
    assert dt.registry_terms(root) == ["peer-one", "peer-two"]


def test_environment_id_variable_also_excludes_self(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT_ID", "box-env")
    root = _project(tmp_path, "somewhere", ["box-env", "peer-one"])
    assert dt.registry_terms(root) == ["peer-one"]


def test_env_local_names_self_when_the_variable_is_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    root = _project(tmp_path, "somewhere", ["box-env", "peer-one"])
    (root / ".env.local").write_text('OTHER=1\nENVIRONMENT_ID="box-env"\n', encoding="utf-8")
    assert dt.registry_terms(root) == ["peer-one"]


def test_effective_terms_put_static_first_and_list_a_shared_term_once(tmp_path, monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    root = _project(tmp_path, "self-env", ["self-env", "peer-one", "peer-two"])
    assert dt.effective_terms(root) == ["alpha-term", "peer-one", "peer-two"]


def test_effective_text_is_lf_only_and_parses_to_the_effective_terms(tmp_path, monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    root = _project(tmp_path, "self-env", ["self-env", "peer-one", "peer-two"])
    text = dt.effective_text(root)
    assert "\r" not in text
    assert dt._terms_of(text) == dt.effective_terms(root)
    assert "# comment" in text  # the static file's own comments survive


def test_cli_prints_exactly_the_effective_text(tmp_path, monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    root = _project(tmp_path, "self-env", ["self-env", "peer-two"])
    out = subprocess.run([sys.executable, str(SCRIPTS / "_domain_terms.py"), str(root)],
                         capture_output=True, check=True)
    assert out.stdout == dt.effective_text(root).encode("utf-8")


def test_an_unreadable_registry_degrades_to_the_static_file_alone(tmp_path):
    root = tmp_path / "bare"
    (root / "core" / "config").mkdir(parents=True)
    (root / "core" / "config" / "domain-term-blocklist.txt").write_text("alpha-term\n", encoding="utf-8")
    assert dt.registry_terms(root) == []
    assert dt.effective_terms(root) == ["alpha-term"]
    envs = root / "core" / "config" / "environments"
    envs.mkdir()
    (envs / "broken.yaml").write_text("environment_id: [unclosed\n", encoding="utf-8")
    assert dt.effective_terms(root) == ["alpha-term"]


def test_a_missing_static_file_still_raises(tmp_path):
    root = tmp_path / "no-list"
    (root / "core" / "config").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        dt.effective_terms(root)


def test_the_shipped_blocklist_file_names_no_registry_deployment():
    ids = dt.registry_terms(REPO)
    text = (REPO / "core" / "config" / "domain-term-blocklist.txt").read_text(encoding="utf-8")
    for i in ids:
        assert i not in text, f"a registry deployment id is listed in the shipped blocklist: {i}"
    assert set(ids) <= set(dt.effective_terms(REPO))


def test_the_commit_gate_and_the_census_read_the_effective_list(tmp_path, monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    root = _project(tmp_path, "self-env", ["self-env", "peer-two"])
    gate = _load(SCRIPTS / "domain-leak-commit-gate.py", "dlcg_derivation")
    assert "peer-two" in gate.load_terms(root)
    census = _load(SCRIPTS / "domain-term-census.py", "census_derivation")
    assert set(dt.registry_terms(REPO)) <= set(census.read_blocklist())


def _init_repo(path: Path, ids, static: str = "alpha-term\n") -> Path:
    """A real git repo carrying the registry, so a linked worktree can be made from it."""
    import subprocess as _sp
    path.mkdir(parents=True)
    (path / "core" / "config" / "environments").mkdir(parents=True)
    (path / "core" / "config" / "domain-term-blocklist.txt").write_text(static, encoding="utf-8")
    for i in ids:
        (path / "core" / "config" / "environments" / f"{i}.yaml").write_text(
            f"environment_id: {i}\nbackend: local\n", encoding="utf-8")
    (path / ".gitignore").write_text(".env.local\n", encoding="utf-8")
    # The main checkout's own .env.local names the deployment (git-ignored, so a
    # linked worktree does NOT carry it — that is the trap  fixes).
    (path / ".env.local").write_text("ENVIRONMENT_ID=self-env\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"]):
        _sp.run(["git", "-C", str(path)] + args, check=True, capture_output=True)
    return path


def test_a_linked_worktree_excludes_the_own_name_resolved_from_the_main_checkout(
        tmp_path, monkeypatch):
    """ outcome 1: in a linked worktree with ENVIRONMENT_ID unset and no
    .env.local, registry_terms resolves the own name from the MAIN checkout, so the
    deployment's own id is NOT a peer term (the domain-leak gate then accepts an
    added '<id>@<own>' line), while a genuine peer is still refused (positive control).
    """
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    import subprocess as _sp
    main = _init_repo(tmp_path / "self-env", ["self-env", "peer-one"])
    wt = tmp_path / "a-scratch-folder-name"  # NOT named after the deployment
    _sp.run(["git", "-C", str(main), "worktree", "add", "-q", "--detach", str(wt), "HEAD"],
            check=True, capture_output=True)
    # The worktree carries no .env.local (git-ignored) — confirm the trap is real.
    assert not (wt / ".env.local").exists()
    terms = dt.registry_terms(wt)
    assert "self-env" not in terms, "own id read as a peer in a linked worktree"
    assert "peer-one" in terms, "a genuine peer was wrongly excluded (positive control)"


def test_a_linked_worktree_still_refuses_a_peer_name(tmp_path, monkeypatch):
    """The positive control the outcome names: a peer deployment's id in a worktree is
    still a derived term, so the domain-leak gate refuses it there exactly as in the
    main checkout. Pairs with the exclusion test above so the fix cannot be read as
    'drop every registry id in a worktree'."""
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    import subprocess as _sp
    main = _init_repo(tmp_path / "self-env", ["self-env", "peer-one", "peer-two"])
    wt = tmp_path / "another-scratch-name"
    _sp.run(["git", "-C", str(main), "worktree", "add", "-q", "--detach", str(wt), "HEAD"],
            check=True, capture_output=True)
    terms = dt.registry_terms(wt)
    assert "peer-one" in terms and "peer-two" in terms
    assert "self-env" not in terms
    # And the gate reads the same list: a peer term is present, the own id is not.
    gate = _load(SCRIPTS / "domain-leak-commit-gate.py", "dlcg_worktree_gate")
    gate_terms = gate.load_terms(wt)
    assert "peer-one" in gate_terms and "self-env" not in gate_terms
