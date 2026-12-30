"""test_promote_confidentiality_gate.py — : promote-to-upstream.sh will not push private data.

promote plants into the target, then (Step 5.5) scans the PLANTED tree before anything
leaves the machine. Subprocess tests on purpose: the observables that matter are the
PROCESS EXIT CODE and what reached the remote (the gh shim's capture and the bare
repo), not a message string (see test_seed_commit_refusal_exit_code.py for the
incident that made that the rule).

EXIT VOCABULARY (SSOT: the "Exit:" block in promote-to-upstream.sh)
  12  the scan BLOCKED the planted tree (also: the plant itself was stopped by it)
  13  the scan could not produce a verdict, or produced no PR-body section

FIXTURE HYGIENE: this file ships in the seed and is scanned by the gate it tests; the
only deployment-shaped literal is a synthetic registry stem that no real registry holds.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_promote import (  # noqa: E402
    _GIT,
    _git,
    _mk_gh_dispatch_shim,
    _mk_target_with_remote,
    _mk_world,
    _no_platform_memo,  # noqa: F401  (autouse; imported so the fixture source stays clean here too)
    _run_promote_dry,
    _run_promote_pr,
    _setup_promote_source,
    requires_git,
)

PROMOTE_SH = CORE_SCRIPTS / "promote-to-upstream.sh"
CLIENT_STEM = "zz-fixture-client"      # not in the fixture source's registry => not declared public
BRANCH = "promote/v1.0.0"


# ---------------------------------------------------------------- fixture plumbing
def _scripts(src: Path) -> Path:
    return src / "core" / "scripts"


def _recommit(src: Path, version: str = "1.0.0") -> None:
    """Fold working-tree edits into the fixture's one commit and re-point the release tag
    at it: promote Step 1 wants a clean tree whose HEAD is the tag."""
    _git(src, "add", "-A")
    _git(src, "commit", "-q", "--amend", "--no-edit")
    _git(src, "tag", "-f", "-a", f"v{version}", "-m", f"Release v{version}")


def _leak_into_target(tgt: Path) -> None:
    """The state a past promotion left on a downstream's main: a registry entry naming a
    deployment the SOURCE registry does not declare public. The stub plant keeps it, as the
    real engine's preserve-at-destination rule does. The commit is dated like the target's
    init commit so the version/direction classification still sees the source as newer."""
    entry = tgt / "core" / "config" / "environments" / f"{CLIENT_STEM}.yaml"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(f"environment_id: {CLIENT_STEM}\nbackend: local\n", encoding="utf-8")
    _git(tgt, "add", "-A")
    subprocess.run([_GIT, "-C", str(tgt), "commit", "-q", "-m", "preserved deployment entry"],
                   capture_output=True, text=True, check=True,
                   env={**os.environ, "GIT_COMMITTER_DATE": "2020-01-02T00:00:00+0000"})
    _git(tgt, "push", "-q", "origin", "main")


def drift_ledger(tmp_path: Path, src: Path, tgt: Path, version: str = "1.0.0") -> dict:
    """The operator's drift override with a ledger that names this release and both commits."""
    ledger = tmp_path / "ledger.md"
    ledger.write_text(f"v{version} source {_git(src, 'rev-parse', 'HEAD').stdout.strip()} "
                      f"target {_git(tgt, 'rev-parse', 'HEAD').stdout.strip()}: nothing to carry\n", encoding="utf-8")
    return {"PROMOTE_ALLOW_DRIFT": "1", "PROMOTE_DRIFT_LEDGER": str(ledger)}


def _run(tmp_path, *extra_args, mutate_src=None, leak=False):
    """One full --pr promotion against the dispatch gh shim.
    Returns (result, gh-capture text, bare remote, target clone).

    A leaky target also trips the drift gate (a target-only entry reads as orphan risk), so
    leak=True runs under the operator's drift override. That is the realistic route to the
    leak, and it makes the BLOCKED tests prove the scan is not waved through by that override."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    if mutate_src is not None:
        mutate_src(src)
        _recommit(src)
    world = _mk_world(tmp_path, "frontier")
    tgt, bare = _mk_target_with_remote(tmp_path, "0.0.1")
    if leak:
        _leak_into_target(tgt)
    shim, cap = _mk_gh_dispatch_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, *extra_args, shim_dir=shim, gh_capture=cap,
                        extra_env=drift_ledger(tmp_path, src, tgt) if leak else None)
    return r, (cap.read_text(encoding="utf-8") if cap.exists() else ""), bare, tgt


def _nothing_left_the_machine(cap: str, bare: Path, out: str) -> None:
    assert "pr create" not in cap and "pr merge" not in cap, "a refused promotion reached gh:\n" + cap
    assert BRANCH not in _git(bare, "branch").stdout, "a refused promotion pushed its branch\n" + out[-2000:]


# ---------------------------------------------------------------- clean: the verdict rides in the PR body
@requires_git
def test_clean_pr_carries_the_verdict_in_the_body(tmp_path):
    r, cap, _bare, _tgt = _run(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "confidentiality scan: CLEAN" in r.stdout
    assert "pr create" in cap, "the clean run never opened a PR, so the body assertions would be vacuous"
    assert "Automated framework promotion v1.0.0" in cap, "the original body sentence must still lead"
    assert "### Confidentiality scan" in cap and "Verdict: **CLEAN**" in cap
    assert re.search(r"tree digest `[0-9a-f]{64}`", cap), "the verdict must be bound to a tree digest"


# ---------------------------------------------------------------- BLOCKED => 12, nothing leaves the machine
@requires_git
def test_blocked_verdict_refuses_push_pr_and_merge(tmp_path):
    r, cap, bare, tgt = _run(tmp_path, "--auto-merge", leak=True)
    out = r.stdout + r.stderr
    assert "confidentiality scan of the planted tree" in out, ("the run never reached Step 5.5, so the rc "
                                                               "assertion would be vacuous:\n" + out[-3000:])
    assert r.returncode == 12, f"expected exit 12 (scan BLOCKED), got {r.returncode}\n{out[-3000:]}"
    assert "registry-entry" in out and f"{CLIENT_STEM}.yaml" in out, "the finding must name rule and path"
    assert "nothing pushed, no PR, no merge" in out
    _nothing_left_the_machine(cap, bare, out)
    assert _git(tgt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main", "the live checkout moved"


@requires_git
def test_removing_the_leak_lets_the_same_promotion_through(tmp_path):
    """The other direction, same fixture shape: without the leak the gate must not refuse,
    or it would block every promotion forever."""
    r, cap, _bare, _tgt = _run(tmp_path, "--auto-merge", leak=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "pr create" in cap and "pr merge" in cap


# ---------------------------------------------------------------- no verdict => 13 (fail-closed)
def _drop_scanner(src: Path) -> None:
    (_scripts(src) / "confidentiality-scan.sh").unlink()
    (_scripts(src) / "confidentiality-scan.py").unlink()


def _corrupt_registry(src: Path) -> None:
    (src / "core" / "config" / "environments" / "local.yaml").write_text("- not\n- a mapping\n", encoding="utf-8")


@requires_git
@pytest.mark.parametrize("mutate", [_drop_scanner, _corrupt_registry], ids=["scanner-missing", "registry-unreadable"])
def test_no_verdict_refuses_with_13_and_nothing_leaves(tmp_path, mutate):
    r, cap, bare, _tgt = _run(tmp_path, "--auto-merge", mutate_src=mutate)
    out = r.stdout + r.stderr
    assert "confidentiality scan of the planted tree" in out, "the run never reached Step 5.5:\n" + out[-3000:]
    assert r.returncode == 13, f"expected exit 13 (no verdict), got {r.returncode}\n{out[-3000:]}"
    assert "could not produce a verdict" in out
    _nothing_left_the_machine(cap, bare, out)


def _scanner_says_clean_and_writes_nothing(src: Path) -> None:
    (_scripts(src) / "confidentiality-scan.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")


@requires_git
def test_clean_without_a_pr_section_refuses_with_13(tmp_path):
    """A pass that left nothing to put in the PR body would push a PR with no verdict in it."""
    r, cap, bare, _tgt = _run(tmp_path, "--auto-merge", mutate_src=_scanner_says_clean_and_writes_nothing)
    out = r.stdout + r.stderr
    assert "confidentiality scan of the planted tree" in out, "the run never reached Step 5.5:\n" + out[-3000:]
    assert r.returncode == 13, f"expected exit 13, got {r.returncode}\n{out[-3000:]}"
    assert "wrote no verdict section" in out
    _nothing_left_the_machine(cap, bare, out)


# A scanner that fails AFTER writing a section: only the exit-code switch can stop it. Without
# this case the empty-section guard above catches every no-verdict fixture and masks the switch's
# default arm (mutation proof M2, 2026-10-21: removing that arm left the suite green).
_SCANNER_EXITS_7_AFTER_WRITING_A_SECTION = (
    "#!/usr/bin/env bash\n"
    'out=""\n'
    'while [ $# -gt 0 ]; do if [ "$1" = "--pr-body-out" ]; then out="$2"; fi; shift; done\n'
    '[ -n "$out" ] && printf "### Confidentiality scan\\n- Verdict: **CLEAN** (0 finding(s))\\n" > "$out"\n'
    "exit 7\n"
)


def _scanner_exits_unreadably_with_a_section(src: Path) -> None:
    (_scripts(src) / "confidentiality-scan.sh").write_text(_SCANNER_EXITS_7_AFTER_WRITING_A_SECTION, encoding="utf-8")


@requires_git
def test_unreadable_scanner_exit_refuses_even_with_a_section_in_hand(tmp_path):
    r, cap, bare, _tgt = _run(tmp_path, "--auto-merge", mutate_src=_scanner_exits_unreadably_with_a_section)
    out = r.stdout + r.stderr
    assert "confidentiality scan of the planted tree" in out, "the run never reached Step 5.5:\n" + out[-3000:]
    assert r.returncode == 13, f"expected exit 13, got {r.returncode}\n{out[-3000:]}"
    assert "could not produce a verdict (exit 7)" in out
    _nothing_left_the_machine(cap, bare, out)


# ---------------------------------------------------------------- the plant's own refusal keeps its code
def _plant_exits(rc: int):
    def mutate(src: Path) -> None:
        (_scripts(src) / "seed-transplant.sh").write_text(
            f"#!/usr/bin/env bash\necho 'stub plant: refusing' >&2\nexit {rc}\n", encoding="utf-8")
    return mutate


@requires_git
@pytest.mark.parametrize("plant_rc,want_rc", [(12, 12), (13, 13), (14, 14), (15, 15), (7, 1)],
                         ids=["blocked", "no-verdict", "purity-blocked", "purity-no-verdict", "other"])
def test_plant_refusal_codes_are_not_collapsed_into_a_generic_failure(tmp_path, plant_rc, want_rc):
    r, cap, bare, _tgt = _run(tmp_path, "--auto-merge", mutate_src=_plant_exits(plant_rc))
    out = r.stdout + r.stderr
    assert r.returncode == want_rc, f"plant exit {plant_rc} -> expected {want_rc}, got {r.returncode}\n{out[-3000:]}"
    if want_rc in (12, 13):
        assert "stopped by the confidentiality scan" in out
    elif want_rc in (14, 15):
        assert "stopped by the domain purity gate" in out
    else:
        assert "seed plant failed" in out
    _nothing_left_the_machine(cap, bare, out)


# ---------------------------------------------------------------- the purity gate's baseline under --pr
def _plant_records_its_args(src: Path) -> None:
    """A plant that writes the arguments promote passed it, one per line, then refuses as the
    purity gate would, so the run stops there."""
    (_scripts(src) / "seed-transplant.sh").write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$TMPDIR/plant-args.txt"\nexit 14\n', encoding="utf-8")


def _purity_baseline_passed(tmp_path: Path) -> str:
    args = (tmp_path / "tmpdir" / "plant-args.txt").read_text(encoding="utf-8").splitlines()
    assert "--purity-baseline" in args, f"promote --pr passed the plant no purity baseline: {args}"
    return args[args.index("--purity-baseline") + 1]


def _dated_commit(repo: Path, parent: str, message: str) -> str:
    """A commit with parent's tree, dated like the target's init commit (the version/direction
    classification must still see the source as newer)."""
    env = {**os.environ, "GIT_AUTHOR_DATE": "2020-01-02T00:00:00+0000",
           "GIT_COMMITTER_DATE": "2020-01-02T00:00:00+0000"}
    r = subprocess.run([_GIT, "-C", str(repo), "commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", message],
                       capture_output=True, text=True, check=True, env=env)
    return r.stdout.strip()


@requires_git
def test_a_new_pr_branch_is_held_to_the_target_head(tmp_path):
    r, _cap, _bare, tgt = _run(tmp_path, mutate_src=_plant_records_its_args)
    assert r.returncode == 14, r.stdout + r.stderr
    assert _purity_baseline_passed(tmp_path) == _git(tgt, "rev-parse", "main").stdout.strip()


@requires_git
def test_a_reused_pr_branch_is_held_to_its_fork_point_not_its_tip(tmp_path):
    """A commit that reached the branch without a plant must count as the next plant's growth,
    and main moving on must not move the baseline: the fork point is neither tip."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    _plant_records_its_args(src)
    _recommit(src)
    world = _mk_world(tmp_path, "frontier")
    tgt, _bare = _mk_target_with_remote(tmp_path, "0.0.1")
    fork = _git(tgt, "rev-parse", "main").stdout.strip()
    _git(tgt, "update-ref", f"refs/heads/{BRANCH}", _dated_commit(tgt, fork, "a commit no plant made"))
    _git(tgt, "update-ref", "refs/heads/main", _dated_commit(tgt, fork, "main moved on"))
    _git(tgt, "push", "-q", "origin", "main")
    shim, cap = _mk_gh_dispatch_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap)
    assert r.returncode == 14, r.stdout + r.stderr
    assert _purity_baseline_passed(tmp_path) == fork


# ---------------------------------------------------------------- the merge decision defends itself
def _make_step_5_5_non_fatal(src: Path) -> None:
    """Simulate a later edit that stops Step 5.5 from exiting: the merge arm must still refuse."""
    p = _scripts(src) / "promote-to-upstream.sh"
    text = p.read_text(encoding="utf-8")
    a, b = text.index("# --- Step 5.5"), text.index("# --- Step 6")
    block = text[a:b]
    patched = block.replace("exit 12", ":").replace("exit 13", ":")
    assert patched != block, "sabotage did not apply: Step 5.5 no longer leaves via 'exit 12' / 'exit 13'"
    p.write_text(text[:a] + patched + text[b:], encoding="utf-8")


@requires_git
def test_auto_merge_arm_refuses_without_a_clean_verdict_even_if_step_5_5_stops_exiting(tmp_path):
    r, cap, _bare, _tgt = _run(tmp_path, "--auto-merge", leak=True, mutate_src=_make_step_5_5_non_fatal)
    out = r.stdout + r.stderr
    assert "pr create" in cap, "the sabotaged run never reached the merge decision:\n" + out[-3000:]
    assert "pr merge" not in cap, "auto-merge ran on a verdict that was not CLEAN"
    assert "--auto-merge REFUSED: confidentiality verdict is" in out
    assert "Verdict: **BLOCKED**" in cap, "the PR body must carry the actual verdict, not a hardcoded one"


# ---------------------------------------------------------------- dry-run says what a real run would do
@requires_git
def test_dry_run_announces_the_scan(tmp_path):
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, _bare = _mk_target_with_remote(tmp_path, "0.0.1")
    r = _run_promote_dry(src, tgt, world)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "would: confidentiality-scan.sh --gate" in r.stdout


# ---------------------------------------------------------------- structural pin (never sufficient alone)
def test_gate_shape_is_fail_closed_and_precedes_every_push():
    """The behavioral tests above are the proof; this pins the shapes they cannot see:
    the order of the steps and the default arm of the exit-code switch."""
    code = [ln for ln in PROMOTE_SH.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#")]
    text = "\n".join(code)
    call = text.index('confidentiality-scan.sh" --gate')
    assert call < text.index("git push -u origin"), "the scan must precede the push"
    assert call < text.index('"$GH_BIN" pr create'), "the scan must precede PR creation"
    block = text[text.index("case $CONF_RC in"):]
    block = block[:block.index("esac")]
    assert re.search(r'^\s*0\)\s*CONF_VERDICT="CLEAN"', block, re.M), "only exit 0 may set CLEAN"
    assert "exit 12" in block[block.index("12)"):block.index("*)")]
    assert "exit 13" in block[block.index("*)"):], "the default arm must refuse with 13"
    assert text.index('"${CONF_VERDICT:-}" != "CLEAN"') < text.index('"$PR_MERGEABLE" != "MERGEABLE"'), \
        "the merge chain must test the verdict first"
    assert "CONF_PR_SECTION" in text[text.index("PR_BODY+="):text.index("PR_BODY+=") + 80]
    assert '--body "$PR_BODY"' in text
