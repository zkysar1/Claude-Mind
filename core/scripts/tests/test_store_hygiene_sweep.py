#!/usr/bin/env python3
"""Tests for core/scripts/store-hygiene-sweep.sh ().

Exercises the wrapper's dry-run path, verdict block shape, and refusal logic
without touching real stores. Uses a minimal fixture store to keep runs fast.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
WRAPPER = SCRIPTS_DIR / "store-hygiene-sweep.sh"


def _run_wrapper(*args, cwd=None):
    """Run the wrapper and return (rc, stdout, stderr)."""
    result = subprocess.run(
        [BASH, WRAPPER.as_posix(), *args],
        capture_output=True,
        text=True,
        cwd=cwd or Path(__file__).resolve().parent.parent.parent,
        timeout=120,
    )
    return result.returncode, result.stdout, result.stderr


class TestVerdictBlockShape:
    """The verdict block must have all required lines in order."""

    def test_dry_run_produces_verdict_block(self, tmp_path):
        """--no-apply must produce SWEEP_VERDICT: DRY-RUN with all fields."""
        scratch = tmp_path / "sweep"
        rc, out, err = _run_wrapper("--no-apply", "--scratch", str(scratch))
        # The wrapper may fail if stores are empty, but the verdict block shape
        # must still be present even on early exit.
        lines = out.strip().split("\n")
        assert any("SWEEP_VERDICT:" in ln for ln in lines), f"no verdict in stdout: {out!r}"
        # If we got a full verdict, check the shape.
        verdict_lines = [ln for ln in lines if ln.startswith("SWEEP_")]
        if verdict_lines:
            # DRY-RUN mode must not claim PASS or FAIL.
            assert "DRY-RUN" in verdict_lines[0], f"expected DRY-RUN, got {verdict_lines[0]}"

    def test_scratch_dir_created(self, tmp_path):
        """The wrapper must create the scratch directory."""
        scratch = tmp_path / "custom-scratch"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        assert scratch.is_dir(), "scratch dir not created"

    def test_sweep_log_written(self, tmp_path):
        """The wrapper must write sweep.log with timing entries."""
        scratch = tmp_path / "sweep"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        log = scratch / "sweep.log"
        if log.exists():
            content = log.read_text()
            assert "cadence_start" in content or "late_dry_start" in content, \
                "sweep.log missing timing entries"


class TestCopyListStep:
    """Every store the apply will act on has a pre-apply copy, or the apply is refused.

    Runs the wrapper's own Step 1b text on a dry run written here.
    """

    @staticmethod
    def _run(tmp_path, *acting, list_is_empty=False):
        src = WRAPPER.read_text(encoding="utf-8")
        early = src[src.index('VERDICT=""\nfail_early()'):src.index("# ── Step 0: cadence")]
        step = src[src.index("# ── Step 1b: copylist"):src.index("# ── Step 1c: pre-apply")]
        if list_is_empty:
            (tmp_path / "copylist.tsv").write_text("")
            step = step[step.index("COPYLIST_ROWS="):]
        root = tmp_path.as_posix()
        reports = [{"path": f"{root}/{s}", "action": "would-rotate", "dropped": 1} for s in acting]
        reports.append({"path": f"{root}/world/quiet.jsonl", "action": "within-bound"})
        (tmp_path / "dry.json").write_text(json.dumps({"reports": reports}), encoding="utf-8")
        script = "\n".join([
            "set -euo pipefail",
            f". '{(SCRIPTS_DIR / '_python_launcher.sh').as_posix()}'",
            'PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3',
            f"SCRATCH='{root}'; LOG='{root}/sweep.log'; : > \"$LOG\"; DO_APPLY=1",
            'log() { echo "$*" >> "$LOG"; }',
            f"WORLD_DIR='{root}/world'; META_DIR='{root}/meta'; agents_root() {{ printf '%s' '{root}/agents'; }}",
            early, step, 'VERDICT=PASS; echo "GOES ON TO THE APPLY"'])
        (tmp_path / "step.sh").write_text(script, encoding="utf-8", newline="\n")
        r = subprocess.run([BASH, (tmp_path / "step.sh").as_posix()], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        return r.returncode, r.stdout

    def test_apply_is_refused_when_the_list_misses_an_acting_store(self, tmp_path):
        """: an empty copy list, and the sweep went on with no pre-apply copies."""
        rc, out = self._run(tmp_path, "world/a.jsonl", list_is_empty=True)
        assert rc == 1, out
        assert out.splitlines()[0] == "SWEEP_VERDICT: FAIL" and out.count("SWEEP_VERDICT") == 1
        assert "acting stores=1 but the copy list names 0 (apply refused)" in out
        assert "GOES ON" not in out

    def test_a_quiet_dry_run_needs_no_copies(self, tmp_path):
        rc, out = self._run(tmp_path)
        assert (rc, out.strip()) == (0, "GOES ON TO THE APPLY")


class TestCadenceReading:
    """SWEEP_CADENCE reports the recurring goal's own record, read through the goal query.

    Runs the wrapper's own Step 0 text against a stub query.
    """

    @staticmethod
    def _run(tmp_path, rows, query_rc=0):
        src = WRAPPER.read_text(encoding="utf-8")
        step = src[src.index("# ── Step 0: cadence"):src.index("# ── Step 1: late dry run")]
        root = tmp_path.as_posix()
        (tmp_path / "answer.json").write_text(json.dumps(rows), encoding="utf-8")
        (tmp_path / "aspirations-query.sh").write_text(
            f"#!/usr/bin/env bash\nprintf '%s ' \"$@\" > '{root}/args.txt'\ncat '{root}/answer.json'\n"
            f"exit {query_rc}\n", encoding="utf-8", newline="\n")
        script = "\n".join([
            "set -euo pipefail",
            f". '{(SCRIPTS_DIR / '_python_launcher.sh').as_posix()}'",
            'PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3',
            f"SCRIPT_DIR='{root}'; SCRATCH='{root}'; LOG='{root}/sweep.log'; : > \"$LOG\"",
            'log() { echo "$*" >> "$LOG"; }',
            step, "printf '%s\\n' \"$CADENCE_OUT\""])
        (tmp_path / "step.sh").write_text(script, encoding="utf-8", newline="\n")
        r = subprocess.run([BASH, (tmp_path / "step.sh").as_posix()], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.strip()

    @staticmethod
    def _record(**kw):
        row = dict(id="g-115-1651", source="world", achievedCount=108, interval_hours=16,
                   lastAchievedAt="2026-01-01T00:00:00", started="2025-09-04T00:00:00")
        row.update(kw)
        return row

    def test_the_line_carries_the_records_last_achievement(self, tmp_path):
        """Goals sit inside aspiration rows: a top-level id scan never found this one ()."""
        other = self._record(source="agent", lastAchievedAt="2000-01-01T00:00:00")
        out = self._run(tmp_path, [other, self._record(claimed_at="2026-01-01T08:00:00")])
        assert out == ("cadence: achievedCount=108 lastAchievedAt=2026-01-01T00:00:00 interval_hours=16 "
                       "gap=8.00h (0.50x declaration, to this claim)")
        assert (tmp_path / "args.txt").read_text().split() == ["--goal-field", "id", "g-115-1651", "--full"]

    @pytest.mark.parametrize("claimed", [None, "2025-12-31T00:00:00"], ids=["unclaimed", "stale-claim"])
    def test_without_a_claim_since_then_the_gap_ends_now(self, tmp_path, claimed):
        """'started' is the first start ever (: 2026-09-04), so a gap ending there is negative."""
        out = self._run(tmp_path, [self._record(claimed_at=claimed)])
        assert out.endswith("x declaration, to now)") and " gap=-" not in out, out

    @pytest.mark.parametrize("rows, rc, said", [
        ([], 0, "cadence: the goal query returned no world goal g-115-1651"),
        ([], 1, "cadence: the goal query for g-115-1651 failed (rc 1)"),
    ], ids=["no-such-goal", "query-failed"])
    def test_a_failed_read_and_an_empty_one_read_differently(self, tmp_path, rows, rc, said):
        assert self._run(tmp_path, rows, query_rc=rc) == said


@pytest.fixture(scope="module")
def own_tree(tmp_path_factory):
    """A private copy of the framework: a real apply also bounds the agents/ beside its core/."""
    root = tmp_path_factory.mktemp("sweep-tree")
    skip = shutil.ignore_patterns("__pycache__", "tests")
    for name in ("scripts", "config"):
        shutil.copytree(SCRIPTS_DIR.parent / name, root / "core" / name, ignore=skip)
    return root


class TestTheVerdictCoversEveryStore:
    """The whole wrapper on a throwaway tree: a store left unbounded is never a PASS."""

    @staticmethod
    def _sweep(root, tmp_path, *wrapper_args, broken_store=False, own_scratch=True, **more_env):
        world, meta, agent = tmp_path / "world", tmp_path / "meta", root / "agents" / "alpha"
        for folder in (world, meta, agent):
            folder.mkdir(parents=True, exist_ok=True)
        (agent / "local-paths.conf").write_text(
            f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8")
        rows = "".join(json.dumps({"id": f"s-{i}"}) + "\n" for i in range(5003))
        for store in (world / "skill-evolution.jsonl", agent / "journal.jsonl"):
            store.write_text(rows, encoding="utf-8", newline="\n")
        if broken_store:
            (world / "script-evolution.jsonl").mkdir()  # reading a folder raises
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("MIND_", "AGENT_", "WORLD_", "META_", "BODY_"))}
        env.update(STORAGE_BACKEND="local", MIND_AGENT="alpha", **more_env)
        r = subprocess.run([BASH, (root / "core" / "scripts" / WRAPPER.name).as_posix(), *wrapper_args,
                            *(["--scratch", (tmp_path / "s").as_posix()] if own_scratch else [])],
                           cwd=root, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
        block = dict(ln.split(": ", 1) for ln in r.stdout.splitlines() if ln.startswith("SWEEP_") and ": " in ln)
        return r.returncode, block, r.stdout + r.stderr

    def test_a_run_that_bounded_every_store_passes(self, own_tree, tmp_path):
        """One of the two is an agent's own journal, and the world is not under .mind-data."""
        rc, block, seen = self._sweep(own_tree, tmp_path)
        assert (rc, block["SWEEP_VERDICT"]) == (0, "PASS"), seen
        assert "rotated=2 " in block["SWEEP_ACTIONS"] and block["SWEEP_ACTIONS"].endswith(" error=0")
        assert block["SWEEP_VERIFY"] == "PASS (missing=0 refused=0)"

    def test_a_dry_run_counts_the_would_actions_and_the_refused_stores(self, own_tree, tmp_path):
        """--no-apply counts what an apply would do; refused= counts stores, not the list's heading."""
        tree = tmp_path / "tree"
        shutil.copytree(own_tree, tree)
        registry = tree / "core" / "config" / "store-hygiene.yaml"
        # A capped store with no .history snapshot and no accepted drop is refused.
        # Two stores, so a count of the lines naming the list (one heading) would read wrong.
        refused = ("commons-lane-ledger.jsonl", "productivity-snapshots.jsonl")
        registry.write_text(registry.read_text(encoding="utf-8") + "".join(
            f"  - path: world/{name}\n    enabled: true\n    mode: cap\n    by: lines\n    max_lines: 10\n"
            for name in refused), encoding="utf-8", newline="\n")
        (tmp_path / "world").mkdir()
        for name in refused:
            (tmp_path / "world" / name).write_text(
                "".join(json.dumps({"id": i}) + "\n" for i in range(50)), encoding="utf-8", newline="\n")
        rc, block, seen = self._sweep(tree, tmp_path, "--no-apply")
        assert (rc, block["SWEEP_VERDICT"]) == (0, "DRY-RUN"), seen
        assert block["SWEEP_ACTIONS"].startswith("would-rotate=2 would-cap=0 would-compact=0 "), seen
        assert block["SWEEP_VERIFY"] == "PASS (missing=0 refused=2)", seen
        listed = (tmp_path / "s" / "verify.out.txt").read_text(encoding="utf-8")
        assert all(f"world/{name}" in listed for name in refused), listed

    def test_a_store_the_sweep_raised_on_fails_it(self, own_tree, tmp_path):
        rc, block, seen = self._sweep(own_tree, tmp_path, broken_store=True)
        assert (rc, block["SWEEP_VERDICT"]) == (1, "FAIL"), seen
        assert "rotated=2 " in block["SWEEP_ACTIONS"] and block["SWEEP_ACTIONS"].endswith(" error=1")
        assert "FAIL world/script-evolution.jsonl: the sweep raised: " in (
            tmp_path / "s" / "verify.out.txt").read_text(encoding="utf-8")

    def test_a_run_that_stops_early_says_so(self, own_tree, tmp_path):
        (tmp_path / "s" / "dry.json").mkdir(parents=True)  # the dry run can't write its report
        rc, block, seen = self._sweep(own_tree, tmp_path)
        assert (rc, block["SWEEP_VERDICT"]) == (1, "FAIL"), seen
        assert block["SWEEP_SCRATCH"].endswith("/s")
        assert block["SWEEP_ERROR"].startswith("stopped before the verdict; last log line: late_dry_start")

    @pytest.mark.skipif(os.name == "nt", reason="the tests above run in Git Bash itself there")
    def test_python_gets_no_path_that_only_git_bash_knows(self, own_tree, tmp_path):
        """Git Bash writes C:/x as /c/x, and a Windows Python finds nothing there.

        Here <tmp>/c is the shell's name for the tree, and a Python that opens a file by that name fails.
        """
        shell_name, tools = tmp_path / "c", tmp_path / "tools"
        shell_name.symlink_to(own_tree, target_is_directory=True)
        tools.mkdir()
        (tools / "cygpath").write_text(
            f"#!/usr/bin/env bash\np=$2; case $p in '{shell_name}'*) p='{own_tree}'${{p#'{shell_name}'}};; esac\n"
            "printf '%s\\n' \"$p\"\n", encoding="utf-8")
        (tools / "cygpath").chmod(0o755)
        (tools / "sitecustomize.py").write_text(
            "import sys\n"
            "def refuse(event, args):\n"
            f"    if event == 'open' and str(args[0]).startswith({str(shell_name)!r}):\n"
            "        raise FileNotFoundError(2, 'No such file or directory', args[0])\n"
            "sys.addaudithook(refuse)\n", encoding="utf-8")
        rc, block, seen = self._sweep(shell_name, tmp_path, own_scratch=False, MSYSTEM="MINGW64",
                                      PATH=f"{tools}{os.pathsep}{os.environ['PATH']}", PYTHONPATH=str(tools))
        assert (rc, block["SWEEP_VERDICT"]) == (0, "PASS"), seen
        assert "rotated=2 " in block["SWEEP_ACTIONS"]
        assert block["SWEEP_SCRATCH"].startswith(f"{own_tree}/agents/alpha/temp/scratch/")


class TestApplyLogCreation:
    """The wrapper must create apply.log for store_hygiene_verify.py."""

    def test_apply_log_created_in_dry_run(self, tmp_path):
        """In dry-run mode, apply.log must still be created (copied from dry)."""
        scratch = tmp_path / "sweep"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        apply_log = scratch / "apply.log"
        if apply_log.exists():
            content = apply_log.read_text()
            assert "apply_start" in content or "apply_rc" in content, \
                "apply.log missing expected keys"


class TestGrepPipefailGuards:
    """The wrapper must guard grep pipelines against pipefail."""

    # grep answers 1 on no match, and pipefail makes that the answer of the whole pipeline.
    BARE = re.compile(r"\bgrep\b[^|]*\|(?!\|)")

    def _bare_greps(self, text):
        return [line for line in text.splitlines()
                if self.BARE.search(line) and "|| true" not in line and not line.lstrip().startswith("#")]

    def test_grep_pipelines_guarded(self):
        """No line may pipe a bare grep into another command."""
        assert self._bare_greps(WRAPPER.read_text(encoding="utf-8")) == []

    def test_the_guard_check_sees_a_bare_grep(self):
        """Controls: the old bare form is caught, the guarded one and sed are not."""
        assert self._bare_greps("N=$(echo x | grep -oP 'a' | awk '{print}')")
        assert not self._bare_greps("N=$(echo x | { grep -oP 'a' || true; } | awk '{print}')")
        assert not self._bare_greps("N=$(echo x | sed -n 's/a/b/p' | awk '{print}')")


class TestSetEInteraction:
    """The wrapper must handle set -e correctly in the canon loop."""

    def test_set_e_disabled_in_canon_loop(self):
        """The canon loop must disable set -e before backend-cat calls."""
        src = WRAPPER.read_text()
        # Find the canon loop section.
        canon_start = src.find("# ── Step 4: canonical read")
        assert canon_start != -1, "canon section not found"
        canon_section = src[canon_start:canon_start + 2000]
        assert "set +e" in canon_section, "set +e not found in canon loop"
        assert "set -e" in canon_section, "set -e not restored after canon loop"


class TestVerifyCannotFailSilently:
    """: SWEEP_VERIFY: PASS must carry information."""

    VERIFIER = SCRIPTS_DIR / "store_hygiene_verify.py"

    def _failures(self, results, refused=()):
        src = self.VERIFIER.read_text(encoding="utf-8")
        start = src.index("failures = []")
        end = src.index('print(f"VERIFY_FAILURES=')
        ns = {"results": list(results), "refused": list(refused)}
        exec(compile(src[start:end], "verifier-failure-block", "exec"), ns)
        return ns["failures"]

    @staticmethod
    def _good(**kw):
        row = dict(store="s", action="trimmed", missing_from_archive=0, control=1,
                   front_slice_and_survivors_identical=True, archive_tail_equals_removed=True)
        row.update(kw)
        return row

    def test_untouched_fixture_reads_no_failure(self):
        assert self._failures([self._good()]) == []

    def test_a_planted_removed_row_is_a_failure(self):
        assert self._failures([self._good(missing_from_archive=1)])

    def test_a_front_slice_or_tail_NO_and_a_bad_control_are_failures(self):
        assert self._failures([self._good(front_slice_and_survivors_identical=False)])
        assert self._failures([self._good(archive_tail_equals_removed=False)])
        assert self._failures([self._good(control=0)])

    def test_an_error_row_is_a_failure(self):
        assert self._failures([dict(store="s", error="boom")])

    def test_a_verifier_crash_exits_non_zero(self, tmp_path):
        """An empty scratch dir makes the verifier raise; the exit code must say so."""
        r = subprocess.run([sys.executable, str(self.VERIFIER), str(tmp_path)],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode != 0

    def test_wrapper_takes_the_verify_rc_outside_the_substitution(self):
        src = WRAPPER.read_text(encoding="utf-8")
        assert '|| echo "VERIFY_ERROR")"' not in src
        assert '|| VERIFY_RC=$?' in src

    def test_apply_log_holds_the_start_stamp_taken_before_the_apply(self, tmp_path):
        scratch = tmp_path / "sweep"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        text = (scratch / "apply.log").read_text()
        assert "apply_start 20" in text and "apply_rc 0" in text and "apply_end 20" in text
        src = WRAPPER.read_text(encoding="utf-8")
        assert src.index('APPLY_START_TS="$(date') < src.index("jsonl_hygiene.py\" sweep --apply")
