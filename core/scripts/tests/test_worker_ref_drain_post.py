"""Tests for worker_ref_drain_post.py and `worker-ref-consume.sh --drain --post` (, unit c).

The post-merge checks decide whether a reducer pushes main, so every test here pins a verdict against a
scripted tool and, where a verdict is read from a tool that can fail quietly, against the failing read too:
a clean exit code with no coverage evidence behind it (guard-5126), an exit 1 that is a crash and not a
finding (guard-5430), a wrapper code that collides with a verdict (guard-5093). Each STOP or UNMEASURED
reason has a fixture that differs from the clean fixture by ONE variable, so the flip is the proof.

The tools (record audit, scoped runner, leak check, surface predicate, health read) are scripts in a tmp
dir wired through the module's TEST-ONLY env seams. The touched-tests check runs REAL pytest on tiny test
files committed into the fixture repo, because its parsing is of pytest's own output.

All git fixtures are self-contained tmp repos; no network, no live daemon, no world store.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import worker_ref_drain_post as wrdp  # noqa: E402

CONSUME = SCRIPTS / "worker-ref-consume.sh"
POST_PY = SCRIPTS / "worker_ref_drain_post.py"
SEAMS = ("WORKER_REF_POST_AUDIT_PY", "WORKER_REF_POST_SUITE_SH", "WORKER_REF_POST_LEAK_SH",
         "WORKER_REF_POST_SURFACE_SH", "WORKER_REF_POST_HEALTH_CMD", "WORKER_REF_POST_SERVED_WAIT_S",
         "WORKER_REF_POST_SERVED_INTERVAL_S")
STORAGE_NAMES = ("STORAGE_S3_BUCKET", "STORAGE_S3_ENDPOINT_URL", "STORAGE_DDB_SESSIONS_TABLE",
                 "STORAGE_DDB_LOCK_TABLE")
OLD = "b" * 40          # a sha the daemon could be serving: not a commit of the fixture repo

GOOD_AUDIT = {"pre_sha": "x", "post_sha": "<working tree>",
              "scope": {"handlers_registered": 3, "audited": 5, "clean": 4, "skipped_absent_at_pre": 1,
                        "not_audited_non_jsonl": 0, "loss": 0},
              "stores": [{"path": "a.jsonl", "handler": "h", "verdict": "CLEAN"}]}
LOSS_STORE = {"path": "agents/a/queue.jsonl", "handler": "queue_handler", "verdict": "LOSS", "alarm_count": 2,
              "alarm_ids": [{"id": "g-001-1", "priority": "HIGH", "status_at_pre": "pending", "title": "t"},
                            {"id": "g-001-2", "priority": "LOW", "status_at_pre": "pending", "title": "u"}],
              "regression_count": 0}
LEAK_CLEAN = ("SCOPE: the seed ships 10 files; no hit fell outside it.\n"
              "CLEAN: No domain terms found in framework files.\n")
LEAK_FOUND = "core/x.py:3:an Acme term\n\nRun with --verbose for full details.\n"

PASSING = "def test_ok():\n    assert 1 + 1 == 2\n"
FAILING = "def test_bad():\n    assert 1 + 1 == 3\n"
MAIN_STYLE = "import sys\n\nif __name__ == '__main__':\n    sys.exit(0)\n"
# Each decorator line starts a new literal: glued onto a newline escape it reads as an address to the confidentiality scan.
DAEMON_ONLY = ("import pytest\n\n\n"
               "@pytest.mark.daemon_integration\ndef test_d():\n    assert True\n")
BROKEN = "def test_x(:\n"
SKIPPED = ("import pytest\n\n\n"
           "@pytest.mark.skip(reason='needs a service')\ndef test_s():\n    assert True\n")
ENV_PIN = ("import os\n\n\ndef test_env_is_hermetic():\n"
           "    assert os.environ.get('STORAGE_BACKEND') == 'local'\n"
           "    for n in %r:\n        assert n not in os.environ, n\n" % (STORAGE_NAMES,))


def _run(cmd, cwd=None, env=None):
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, text=True, timeout=300)


def _git(repo, *args):
    r = _run(["git", "-C", str(repo), *args])
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


def _write_tree(repo, files):
    for rel, text in files.items():
        p = Path(repo) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


class Rig:
    """A repo with two commits (pre, then HEAD), a saved plan whose planned.pre is the first, and every tool
    scripted CLEAN. A test changes ONE tool and runs."""

    def __init__(self, tmp_path, monkeypatch, pre_files=None, head_files=None):
        self.mp = monkeypatch
        self.repo, self.tools = tmp_path / "work", tmp_path / "tools"
        self.tools.mkdir()
        assert _run(["git", "init", "-q", "--initial-branch=main", str(self.repo)]).returncode == 0
        _git(self.repo, "config", "user.email", "t@t")
        _git(self.repo, "config", "user.name", "t")
        # The real repo's pytest.ini opens with `addopts = -q`, which doubles with the module's own flag.
        _write_tree(self.repo, {"f.txt": "a\n", "pytest.ini": "[pytest]\naddopts = -q\n", **(pre_files or {})})
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "pre")
        self.pre = _git(self.repo, "rev-parse", "HEAD")
        _write_tree(self.repo, {"mod.py": "x = 1\n", **(head_files or {})})
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "merged")
        self.head = _git(self.repo, "rev-parse", "HEAD")
        self.plan = tmp_path / "plan.json"
        self.write_plan({"planned": {"pre": self.pre, "merge": [], "refused": [], "tree": None,
                                     "verify_first": False}})
        monkeypatch.setenv("WORKER_REF_POST_SERVED_WAIT_S", "0")
        monkeypatch.setenv("WORKER_REF_POST_SERVED_INTERVAL_S", "0")
        for n in STORAGE_NAMES:
            monkeypatch.delenv(n, raising=False)
        self.audit()
        self.suite()
        self.leak()
        self.surface()
        self.health([self.head, self.head])

    def write_plan(self, doc):
        self.plan.write_text(json.dumps(doc))

    def _script(self, name, text, seam):
        p = self.tools / name
        p.write_text(text)
        p.chmod(0o755)
        self.mp.setenv(seam, str(p))
        return p

    def audit(self, payload=None, rc=0, raw=None, err=""):
        body = raw if raw is not None else json.dumps(GOOD_AUDIT if payload is None else payload)
        argv = (self.tools / "audit.argv").as_posix()
        return self._script("audit.py", "import sys\nopen(%r, 'w').write(' '.join(sys.argv[1:]))\n"
                            "sys.stdout.write(%r)\nsys.stderr.write(%r)\nsys.exit(%d)\n" % (argv, body, err, rc),
                            "WORKER_REF_POST_AUDIT_PY")

    def suite(self, verdict="PASS", rc=0, extra=None, raw=None, pre_sh=""):
        payload = {"verdict": verdict, "reason": "the reason", "selected_count": 3, "corpus_count": 100,
                   "selected_share_pct": 3.0, "elapsed_s": 1.5, "log": "/tmp/x.log", "unmapped_files": [],
                   "skipped_module_files": [], **(extra or {})}
        (self.tools / "suite.out").write_text(raw if raw is not None else json.dumps(payload))
        return self._script("suite.sh", '#!/bin/bash\nd="$(dirname "$0")"\necho "$@" > "$d/suite.argv"\n'
                            'env | grep -E "^STORAGE_" | sort > "$d/suite.env"\n%s\ncat "$d/suite.out"\nexit %d\n'
                            % (pre_sh, rc), "WORKER_REF_POST_SUITE_SH")

    def leak(self, out=LEAK_CLEAN, rc=0, err=""):
        (self.tools / "leak.out").write_text(out)
        (self.tools / "leak.err").write_text(err)
        return self._script("leak.sh", '#!/bin/bash\nd="$(dirname "$0")"\ncat "$d/leak.out"\n'
                            'cat "$d/leak.err" >&2\nexit %d\n' % rc, "WORKER_REF_POST_LEAK_SH")

    def surface(self, default_rc=0, served=None):
        """exit `default_rc` for any base, or the rc mapped to that exact sha (the served sha's own question)."""
        lines = ["*:%d" % default_rc] + ["%s:%d" % kv for kv in (served or {}).items()]
        (self.tools / "surface.map").write_text("\n".join(lines) + "\n")
        (self.tools / "surface.argv").unlink(missing_ok=True)
        return self._script("surface.sh", '#!/bin/bash\nd="$(dirname "$0")"\necho "$1" >> "$d/surface.argv"\n'
                            'rc=$(grep "^$1:" "$d/surface.map" | head -1 | cut -d: -f2)\n'
                            '[ -z "$rc" ] && rc=$(grep "^\\*:" "$d/surface.map" | head -1 | cut -d: -f2)\n'
                            'exit "${rc:-0}"\n', "WORKER_REF_POST_SURFACE_SH")

    def health(self, seq):
        """Each read returns the next entry (the last repeats): a sha, a raw JSON object, or "FAIL"."""
        rows = [s if s == "FAIL" or s.startswith("{") else json.dumps({"git_head_sha": s}) for s in seq]
        (self.tools / "health.seq").write_text("\n".join(rows) + "\n")
        (self.tools / "health.count").unlink(missing_ok=True)
        p = self.tools / "health.sh"
        p.write_text('#!/bin/bash\nd="$(dirname "$0")"\nn=$(cat "$d/health.count" 2>/dev/null || echo 0)\n'
                     'n=$((n+1)); echo "$n" > "$d/health.count"\ntotal=$(wc -l < "$d/health.seq")\n'
                     '[ "$n" -gt "$total" ] && n=$total\nline=$(sed -n "${n}p" "$d/health.seq")\n'
                     'if [ "$line" = "FAIL" ]; then echo boom >&2; exit 7; fi\nprintf \'%s\' "$line"\n')
        # The module runs this string through `bash -c`: quote BASH and hand it forward slashes, or a Windows BASH
        # (C:\Program Files\Git\bin\bash.exe) splits at the space and loses its backslashes (guard-581).
        self.mp.setenv("WORKER_REF_POST_HEALTH_CMD", "'%s' %s" % (Path(BASH).as_posix(), p.as_posix()))

    def argv(self, name):
        p = self.tools / name
        return p.read_text().strip() if p.exists() else None

    def run(self):
        return wrdp.post(str(self.repo), json.loads(self.plan.read_text()))

    def cli(self, *extra):
        return _run([sys.executable, str(POST_PY), "--repo", str(self.repo), "--plan", str(self.plan), *extra])

    def consume(self, *args):
        return _run([BASH, CONSUME.as_posix(), "--repo", str(self.repo), *args])


@pytest.fixture()
def make(tmp_path, monkeypatch):
    return lambda pre_files=None, head_files=None: Rig(tmp_path, monkeypatch, pre_files, head_files)


@pytest.fixture()
def rig(make):
    return make()


def codes(res):
    return [r["code"] for r in res["reasons"]]


def status(res, name):
    return next(c["status"] for c in res["checks"] if c["name"] == name)


def reason(res, code):
    return next(r for r in res["reasons"] if r["code"] == code)


# ---------------------------------------------------------------- the contract: defaults, rc, refusals

def test_defaults_are_the_real_siblings_and_the_pinned_numbers(monkeypatch):
    for seam in SEAMS:
        monkeypatch.delenv(seam, raising=False)
    for env_name, name in (("WORKER_REF_POST_AUDIT_PY", "merge_record_audit.py"),
                           ("WORKER_REF_POST_SUITE_SH", "run-scoped-suite.sh"),
                           ("WORKER_REF_POST_LEAK_SH", "domain-leak-check.sh"),
                           ("WORKER_REF_POST_SURFACE_SH", "mind-api-code-changed.sh")):
        assert wrdp._tool(env_name, name) == str(SCRIPTS / name)
        assert (SCRIPTS / name).is_file(), name
    assert (wrdp.SERVED_WAIT_S, wrdp.SERVED_INTERVAL_S, wrdp.SERVED_MIN_PROBES) == (30.0, 3.0, 2)
    assert wrdp.VERDICT_RC == {"CLEAN": 0, "STOP": 1, "UNMEASURED": 2}
    assert wrdp.RC_FAULT == 4 and wrdp.RC_FAULT not in wrdp.VERDICT_RC.values()


def test_a_clean_run_runs_every_check_and_exits_zero(rig):
    r = rig.cli()
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert lines[0].startswith("drain post-merge checks: plan HEAD %s" % rig.pre[:12])
    assert lines[-1].startswith("drain post-merge: CLEAN | record audit CLEAN | scoped suite CLEAN | "
                                "touched tests N/A | domain leak CLEAN | served head CLEAN | HEAD %s" % rig.head[:12])
    assert not any(l.startswith("  - ") for l in lines)


def test_json_shape(rig):
    r = rig.cli("--json")
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == "CLEAN" and d["pre"] == rig.pre and d["head"] == d["head_end"] == rig.head
    assert d["commits"] == 1 and d["reasons"] == []
    assert [c["name"] for c in d["checks"]] == ["record audit", "scoped suite", "touched tests", "domain leak",
                                                "served head"]


def test_the_range_every_tool_is_asked_about_is_the_plans_head(rig):
    assert rig.run()["verdict"] == "CLEAN"
    assert rig.argv("audit.argv") == "%s --json" % rig.pre
    assert rig.argv("suite.argv") == "--since %s --json" % rig.pre
    assert rig.argv("surface.argv").splitlines()[0] == rig.pre


@pytest.mark.parametrize("args", [["--repo", "x"], ["--plan", "x"], ["--repo", "x", "--plan", "x", "--bogus"]])
def test_a_usage_refusal_is_exit_four_not_a_verdict(args):
    with pytest.raises(SystemExit) as e:
        wrdp.main(args)
    assert e.value.code == 4


def test_a_plan_that_does_not_parse_is_refused_not_checked(rig):
    rig.plan.write_text("not json {")
    r = rig.cli()
    assert (r.returncode, r.stdout) == (4, "")
    assert "REFUSED" in r.stderr and "nothing was checked" in r.stderr
    rig.plan.unlink()
    assert rig.cli().returncode == 4


def test_an_internal_fault_exits_four_and_says_it_is_not_a_verdict(rig, monkeypatch, capsys):
    monkeypatch.setattr(wrdp, "render", lambda res: (_ for _ in ()).throw(RuntimeError("boom")))
    assert wrdp.main(["--repo", str(rig.repo), "--plan", str(rig.plan)]) == 4
    err = capsys.readouterr().err
    assert "NOT a verdict" in err and "RuntimeError: boom" in err


def test_a_faulting_check_is_unmeasured_and_the_others_still_run(rig, monkeypatch):
    def check_record_audit(ctx):
        raise ValueError("boom")
    monkeypatch.setattr(wrdp, "CHECKS", (check_record_audit, *wrdp.CHECKS[1:]))
    res = rig.run()
    assert res["verdict"] == "UNMEASURED" and codes(res) == ["check-fault"]
    assert "ValueError: boom" in reason(res, "check-fault")["text"]
    assert [c["status"] for c in res["checks"]] == ["UNMEASURED", "CLEAN", "N/A", "CLEAN", "CLEAN"]


# ---------------------------------------------------------------- preconditions

@pytest.mark.parametrize("doc", [{}, {"planned": None}, {"planned": {"pre": "abc"}}, {"planned": {"pre": 7}}, []])
def test_a_plan_without_a_usable_pre_is_unmeasured_and_nothing_runs(rig, doc):
    rig.write_plan(doc)
    res = rig.run()
    assert (res["verdict"], codes(res), res["checks"]) == ("UNMEASURED", ["plan-unusable"], [])
    assert rig.argv("audit.argv") is None and rig.argv("suite.argv") is None


def test_a_pre_that_is_not_an_ancestor_of_head_is_a_stop(rig):
    _git(rig.repo, "checkout", "-q", "--orphan", "other")
    _write_tree(rig.repo, {"z.txt": "z\n"})
    _git(rig.repo, "add", "-A")
    _git(rig.repo, "commit", "-q", "-m", "unrelated")
    unrelated = _git(rig.repo, "rev-parse", "HEAD")
    _git(rig.repo, "checkout", "-q", "main")
    rig.write_plan({"planned": {"pre": unrelated, "merge": [], "refused": []}})
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("STOP", ["pre-not-ancestor"])
    assert rig.argv("audit.argv") is None


def test_a_pre_the_repo_cannot_resolve_is_unmeasured_not_a_stop(rig):
    rig.write_plan({"planned": {"pre": "c" * 40, "merge": [], "refused": []}})
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["pre-unreadable"])


def test_head_equal_to_pre_means_nothing_was_checked_and_that_is_not_clean(rig):
    rig.write_plan({"planned": {"pre": rig.head, "merge": [], "refused": []}})
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["nothing-merged"])
    assert rig.argv("audit.argv") is None and rig.argv("suite.argv") is None


def test_a_repo_with_no_head_is_unmeasured(rig, tmp_path):
    res = wrdp.post(str(tmp_path / "no-such-repo"), json.loads(rig.plan.read_text()))
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["head-unresolved"])


# ---------------------------------------------------------------- record audit

def test_a_loss_is_a_stop_that_names_the_store_and_the_known_false_positive_owner(rig):
    rig.audit({**GOOD_AUDIT, "scope": {**GOOD_AUDIT["scope"], "loss": 1}, "stores": [LOSS_STORE]}, rc=1)
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("STOP", ["record-loss"])
    t = reason(res, "record-loss")["text"]
    assert "agents/a/queue.jsonl" in t and "g-001-1" in t and "g-115-11235" in t and "2 non-terminal" in t
    assert status(res, "record audit") == "STOP"


def test_loss_evidence_in_the_report_outranks_an_exit_zero(rig):
    rig.audit({**GOOD_AUDIT, "stores": [LOSS_STORE]}, rc=0)
    assert codes(rig.run()) == ["record-loss"]


def test_a_scope_that_counts_a_loss_is_a_stop_even_at_exit_zero_with_no_store_row(rig):
    rig.audit({**GOOD_AUDIT, "scope": {**GOOD_AUDIT["scope"], "loss": 2}}, rc=0)
    assert codes(rig.run()) == ["record-loss"]


def test_the_losss_own_exit_code_is_a_stop_even_when_the_report_names_no_store(rig):
    rig.audit(GOOD_AUDIT, rc=1)
    res = rig.run()
    assert codes(res) == ["record-loss"] and "none named" in reason(res, "record-loss")["text"]


def test_a_clean_exit_over_zero_clean_stores_is_unmeasured_and_one_clean_store_flips_it(rig):
    empty = {**GOOD_AUDIT, "scope": {**GOOD_AUDIT["scope"], "clean": 0, "audited": 0}, "stores": []}
    rig.audit(empty)
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["audit-empty-scope"])
    rig.audit(GOOD_AUDIT)
    assert rig.run()["verdict"] == "CLEAN"


@pytest.mark.parametrize("kw", [dict(rc=4, raw="", err='{"ok": false, "rc": 4}'), dict(rc=0, raw="not json"),
                                dict(rc=2, raw=json.dumps(GOOD_AUDIT)), dict(rc=0, raw="[1]"),
                                dict(rc=0, raw=json.dumps({"scope": {}, "stores": "x"}))])
def test_an_audit_with_no_readable_report_is_unmeasured(rig, kw):
    rig.audit(**kw)
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["audit-unreadable"])


def test_a_missing_audit_is_unmeasured(rig, monkeypatch):
    monkeypatch.setenv("WORKER_REF_POST_AUDIT_PY", str(rig.tools / "nope.py"))
    assert codes(rig.run()) == ["audit-missing"]


# ---------------------------------------------------------------- scoped suite

@pytest.mark.parametrize("verdict,rc,code,v", [
    ("FAIL", 1, "suite-red", "STOP"),
    ("INCONCLUSIVE", 2, "suite-inconclusive", "UNMEASURED"),
    ("PASS_WITH_GAPS", 2, "suite-gaps", "UNMEASURED"),
    ("PASS", 1, "suite-verdict-mismatch", "UNMEASURED"),
    ("FAIL", 0, "suite-verdict-mismatch", "UNMEASURED"),
    ("INCONCLUSIVE", 0, "suite-verdict-mismatch", "UNMEASURED"),
    ("PASS", 3, "suite-unreadable", "UNMEASURED"),
    ("LIST_ONLY", 0, "suite-unreadable", "UNMEASURED"),
])
def test_each_scoped_verdict_maps_to_its_reason(rig, verdict, rc, code, v):
    rig.suite(verdict, rc, extra={"unmapped_files": ["core/scripts/orphan.py"]})
    res = rig.run()
    assert (res["verdict"], codes(res)) == (v, [code])


def test_a_red_suite_names_the_triage_command_and_the_ownership_caution(rig):
    rig.suite("FAIL", 1, extra={"reason": "pytest exited 1"})
    t = reason(rig.run(), "suite-red")["text"]
    assert "pytest exited 1" in t and "--triage" in t and "--since %s" % rig.pre[:12] in t and "rb-10266" in t


def test_a_pass_with_gaps_names_the_files_nothing_references(rig):
    rig.suite("PASS_WITH_GAPS", 2, extra={"unmapped_files": ["core/scripts/orphan.py"]})
    assert "core/scripts/orphan.py" in reason(rig.run(), "suite-gaps")["text"]


def test_a_qualified_pass_is_clean_and_says_which_files_it_does_not_cover(rig):
    rig.suite("PASS_WITH_SKIPS", 0, extra={"skipped_module_files": ["core/scripts/tests/test_a.py"]})
    res = rig.run()
    assert res["verdict"] == "CLEAN"
    detail = next(c["detail"] for c in res["checks"] if c["name"] == "scoped suite")
    assert "QUALIFIED" in detail and "core/scripts/tests/test_a.py" in detail


@pytest.mark.parametrize("raw", ["", "not json", "[1]"])
def test_a_suite_with_no_readable_verdict_is_unmeasured(rig, raw):
    rig.suite(raw=raw)
    assert codes(rig.run()) == ["suite-unreadable"]


def test_the_suite_and_the_touched_tests_run_in_a_hermetic_environment(make, monkeypatch):
    r = make(head_files={"core/scripts/tests/test_env_pin.py": ENV_PIN})
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    for n in STORAGE_NAMES:
        monkeypatch.setenv(n, "set-in-the-reducer-shell")
    res = r.run()
    assert res["verdict"] == "CLEAN", res["reasons"]
    env = r.argv("suite.env").splitlines()
    assert env == ["STORAGE_BACKEND=local"]
    assert status(res, "touched tests") == "CLEAN"      # the pinned test passed under the same env


@pytest.mark.skipif(os.name != "posix", reason="the process-group kill is the posix path")
def test_a_suite_that_times_out_is_unmeasured_and_its_children_are_killed(rig, monkeypatch):
    # The grandchild must NOT inherit the pipes: if it did, a kill of only the direct child would block
    # communicate() until the orphan exits on its own, which reads as a hang and not as a failed assertion.
    rig.suite(pre_sh='sleep 60 >/dev/null 2>&1 &\necho $! > "$d/grandchild.pid"\nwait')
    monkeypatch.setattr(wrdp, "SUITE_TIMEOUT_S", 1)
    t0 = time.monotonic()
    res = rig.run()
    assert time.monotonic() - t0 < 30, "a timed-out run must end at its timeout, not when its children do"
    assert codes(res) == ["suite-unrun"] and "timed out" in reason(res, "suite-unrun")["text"]
    pid = int((rig.tools / "grandchild.pid").read_text())
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        pytest.fail("the timed-out run left its child process alive")


def test_a_missing_suite_is_unmeasured(rig, monkeypatch):
    monkeypatch.setenv("WORKER_REF_POST_SUITE_SH", str(rig.tools / "nope.sh"))
    assert codes(rig.run()) == ["suite-missing"]


# ---------------------------------------------------------------- touched tests (real pytest)

def test_no_test_file_in_the_range_is_not_applicable_and_a_helper_is_not_a_test(make):
    r = make(head_files={"core/scripts/tests/helper.py": "x = 1\n", "core/scripts/tests/data.txt": "d\n"})
    res = r.run()
    assert status(res, "touched tests") == "N/A" and res["verdict"] == "CLEAN"


def test_an_added_passing_test_runs_and_is_counted(make):
    r = make(head_files={"core/scripts/tests/test_added.py": PASSING})
    res = r.run()
    c = next(c for c in res["checks"] if c["name"] == "touched tests")
    assert (c["status"], c["detail"]) == ("CLEAN", "1 of 1 touched test file(s) ran, 1 passed")
    assert not list(Path(r.repo).rglob(".pytest_cache")), "a run must leave no cache in the repo"


def test_an_added_failing_test_is_a_stop_that_names_it(make):
    res = make(head_files={"core/scripts/tests/test_added.py": FAILING}).run()
    assert (res["verdict"], codes(res)) == ("STOP", ["tests-red"])
    assert "FAILED core/scripts/tests/test_added.py::test_bad" in reason(res, "tests-red")["text"]


def test_a_modified_test_file_runs_too_because_the_scoped_runner_never_selects_it(make):
    r = make(pre_files={"core/scripts/tests/test_old.py": PASSING},
             head_files={"core/scripts/tests/test_old.py": FAILING})
    assert codes(r.run()) == ["tests-red"]


def test_a_file_named_like_pytests_other_default_is_run_too(make):
    res = make(head_files={"core/scripts/tests/thing_test.py": PASSING}).run()
    assert status(res, "touched tests") == "CLEAN"


@pytest.mark.parametrize("text", [MAIN_STYLE, DAEMON_ONLY])
def test_a_touched_file_that_collects_no_test_is_unmeasured_and_never_a_pass(make, text):
    res = make(head_files={"core/scripts/tests/test_odd.py": text}).run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["tests-zero-collected"])
    t = reason(res, "tests-zero-collected")["text"]
    assert "core/scripts/tests/test_odd.py" in t and "run-invisible-suites.sh --files" in t


def test_a_file_that_collects_nothing_does_not_hide_its_sibling_that_runs(make):
    res = make(head_files={"core/scripts/tests/test_odd.py": MAIN_STYLE,
                           "core/scripts/tests/test_ok.py": PASSING}).run()
    c = next(c for c in res["checks"] if c["name"] == "touched tests")
    assert codes(res) == ["tests-zero-collected"] and c["detail"] == "1 of 2 touched test file(s) ran, 1 passed"


def test_a_touched_file_that_does_not_collect_at_all_is_unmeasured(make):
    res = make(head_files={"core/scripts/tests/test_broken.py": BROKEN}).run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["tests-uncollected"])


def test_a_touched_test_that_only_skips_proves_nothing(make):
    res = make(head_files={"core/scripts/tests/test_skipped.py": SKIPPED}).run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["tests-aborted"])
    assert "counted 0 passed" in reason(res, "tests-aborted")["text"]


# ---------------------------------------------------------------- domain leak

def test_a_clean_leak_check_reports_its_scope_without_the_dangling_colon(rig):
    rig.leak("SCOPE: the seed ships 3953 files; 16 hit(s) in files it does not ship were not counted:\n"
             "  not shipped: core/config/x.yaml (2 hit(s))\nCLEAN: No domain terms found in framework files.\n")
    res = rig.run()
    c = next(c for c in res["checks"] if c["name"] == "domain leak")
    assert c["status"] == "CLEAN" and c["detail"].endswith("were not counted")


def test_an_exit_zero_with_no_clean_line_is_unmeasured_and_the_line_flips_it(rig):
    rig.leak("SCOPE: the seed ships 10 files; no hit fell outside it.\n")
    assert codes(rig.run()) == ["leak-check-unverdicted"]
    rig.leak(LEAK_CLEAN)
    assert rig.run()["verdict"] == "CLEAN"


def test_a_leak_with_its_footer_is_a_stop_naming_the_hits(rig):
    rig.leak(LEAK_FOUND, rc=1)
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("STOP", ["domain-leak"])
    assert "core/x.py:3:an Acme term" in reason(res, "domain-leak")["text"]


def test_an_unscoped_scan_says_a_hit_may_be_outside_the_seed(rig):
    rig.leak("could not resolve the seed include-set; scanning UNSCOPED\n" + LEAK_FOUND, rc=1)
    assert "UNSCOPED" in reason(rig.run(), "domain-leak")["text"]


def test_an_exit_one_without_the_footer_is_an_aborted_run_not_a_leak(rig):
    rig.leak("partial output\n", rc=1)
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["leak-check-unverdicted"])
    assert "aborted run" in reason(res, "leak-check-unverdicted")["text"]


@pytest.mark.parametrize("rc", [2, 127])
def test_any_other_leak_exit_is_unmeasured(rig, rc):
    rig.leak("", rc=rc)
    assert codes(rig.run()) == ["leak-check-unverdicted"]


def test_a_missing_leak_check_is_unmeasured(rig, monkeypatch):
    monkeypatch.setenv("WORKER_REF_POST_LEAK_SH", str(rig.tools / "nope.sh"))
    assert codes(rig.run()) == ["leak-check-missing"]


# ---------------------------------------------------------------- served head

def test_an_unchanged_daemon_surface_is_not_applicable_and_the_daemon_is_never_asked(rig):
    rig.surface(default_rc=1)
    res = rig.run()
    assert status(res, "served head") == "N/A" and res["verdict"] == "CLEAN"
    assert not (rig.tools / "health.count").exists()


def test_a_daemon_serving_head_twice_is_fresh(rig):
    res = rig.run()
    c = next(c for c in res["checks"] if c["name"] == "served head")
    assert (c["status"], c["facts"]["reads"]) == ("CLEAN", 2)
    assert rig.argv("surface.argv").splitlines() == [rig.pre]       # head matched: no per-read predicate


def test_a_daemon_serving_older_code_is_a_stop_naming_both_shas(rig):
    rig.health([OLD, OLD])
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("STOP", ["daemon-stale"])
    t = reason(res, "daemon-stale")["text"]
    assert OLD[:12] in t and rig.head[:12] in t and "mind-api-start.sh --restart" in t and "rb-7302" in t
    assert rig.argv("surface.argv").splitlines() == [rig.pre, OLD, OLD]


def test_a_lagging_sha_whose_code_surface_is_unchanged_is_fresh(rig):
    rig.health([OLD, OLD])
    rig.surface(default_rc=0, served={OLD: 1})
    res = rig.run()
    assert res["verdict"] == "CLEAN"
    assert next(c["detail"] for c in res["checks"] if c["name"] == "served head").endswith("fresh fresh")


def test_a_recycle_that_lands_during_the_wait_is_clean_after_two_fresh_reads(rig, monkeypatch):
    monkeypatch.setenv("WORKER_REF_POST_SERVED_WAIT_S", "60")
    rig.health([OLD, OLD, rig.head, rig.head])
    res = rig.run()
    c = next(c for c in res["checks"] if c["name"] == "served head")
    assert (c["status"], c["facts"]["reads"]) == ("CLEAN", 4)


def test_a_daemon_that_stays_stale_for_the_whole_wait_is_a_stop(rig, monkeypatch):
    monkeypatch.setenv("WORKER_REF_POST_SERVED_WAIT_S", "0.3")
    monkeypatch.setenv("WORKER_REF_POST_SERVED_INTERVAL_S", "0.05")
    rig.health([OLD])
    res = rig.run()
    assert codes(res) == ["daemon-stale"]
    assert next(c["facts"]["reads"] for c in res["checks"] if c["name"] == "served head") >= 2


def test_a_read_that_fails_once_does_not_condemn_a_daemon_that_then_settles(rig, monkeypatch):
    monkeypatch.setenv("WORKER_REF_POST_SERVED_WAIT_S", "60")
    rig.health(["FAIL", rig.head, rig.head])
    assert rig.run()["verdict"] == "CLEAN"


def test_a_daemon_that_is_never_readable_is_unmeasured(rig):
    rig.health(["FAIL"])
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["served-head-unreadable"])
    assert "boom" in reason(res, "served-head-unreadable")["text"]


def test_a_fresh_read_followed_by_a_failed_one_is_unstable_not_fresh(rig):
    rig.health([rig.head, "FAIL"])
    assert codes(rig.run()) == ["served-head-unstable"]


def test_a_stale_read_followed_by_a_fresh_one_is_unstable_not_stale(rig):
    rig.health([OLD, rig.head])
    assert codes(rig.run()) == ["served-head-unstable"]


@pytest.mark.parametrize("reply", ['{"ok": true}', '{"git_head_sha": null}', '{"git_head_sha": "short"}', "not json"])
def test_a_health_reply_with_no_usable_sha_is_unreadable(rig, reply):
    rig.health([reply])
    assert codes(rig.run()) == ["served-head-unreadable"]


def test_a_predicate_that_cannot_answer_for_the_served_sha_is_unreadable_not_stale(rig):
    rig.health([OLD, OLD])
    rig.surface(default_rc=0, served={OLD: 2})
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["served-head-unreadable"])
    assert "surface predicate exited 2" in reason(res, "served-head-unreadable")["text"]


def test_a_surface_predicate_that_fails_or_is_missing_is_unmeasured(rig, monkeypatch):
    rig.surface(default_rc=2)
    assert codes(rig.run()) == ["surface-unmeasured"]
    monkeypatch.setenv("WORKER_REF_POST_SURFACE_SH", str(rig.tools / "nope.sh"))
    assert codes(rig.run()) == ["surface-missing"]


# ---------------------------------------------------------------- aggregation

def test_head_moving_while_the_checks_run_voids_every_verdict(rig):
    rig.suite(pre_sh='git commit -q --allow-empty -m moved')
    res = rig.run()
    assert (res["verdict"], codes(res)) == ("UNMEASURED", ["head-moved"])
    assert res["head_end"] != res["head"] == rig.head


def test_the_strongest_reason_decides_and_every_reason_is_listed(rig):
    rig.audit({**GOOD_AUDIT, "stores": [LOSS_STORE]}, rc=1)
    rig.leak("", rc=127)
    res = rig.run()
    assert res["verdict"] == "STOP" and codes(res) == ["record-loss", "leak-check-unverdicted"]
    assert [r["check"] for r in res["reasons"]] == ["record audit", "domain leak"]
    assert rig.cli().returncode == 1


def test_every_check_runs_even_after_an_early_stop(rig):
    rig.audit({**GOOD_AUDIT, "stores": [LOSS_STORE]}, rc=1)
    rig.run()
    assert rig.argv("suite.argv") is not None and (rig.tools / "health.count").exists()


@pytest.mark.parametrize("verdict,rc", [("STOP", 1), ("UNMEASURED", 2)])
def test_the_exit_code_follows_the_verdict(rig, verdict, rc):
    if verdict == "STOP":
        rig.leak(LEAK_FOUND, rc=1)
    else:
        rig.suite("INCONCLUSIVE", 2)
    r = rig.cli()
    assert r.returncode == rc and r.stdout.splitlines()[-1].startswith("drain post-merge: %s |" % verdict)


# ---------------------------------------------------------------- structural pins

def test_the_module_only_reads_the_repository():
    src = POST_PY.read_text()
    verbs = set(re.findall(r'\bgit\(\s*[\w.]+,\s*"([a-z-]+)"', src))
    assert verbs == {"rev-parse", "merge-base", "rev-list", "diff"}, verbs
    assert not re.search(r"""open\([^)]*['"][wax]b?\+?['"]""", src), "the module must not open a file for writing"
    assert '"git", "-C"' in src and src.count('["git"') == 1


def test_a_full_run_leaves_the_repository_exactly_as_it_found_it(make):
    r = make(head_files={"core/scripts/tests/test_added.py": PASSING})
    before = _git(r.repo, "status", "--porcelain", "--ignored=no", "-uall")
    assert r.run()["verdict"] == "CLEAN"
    after = [l for l in _git(r.repo, "status", "--porcelain", "-uall").splitlines() if "__pycache__" not in l]
    assert after == before.splitlines() == []


def test_hermetic_env_drops_the_storage_names_and_pins_local(monkeypatch):
    for n in STORAGE_NAMES:
        monkeypatch.setenv(n, "x")
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("KEEP_ME", "1")
    env = wrdp.hermetic_env()
    assert env["STORAGE_BACKEND"] == "local" and env["KEEP_ME"] == "1" and not set(STORAGE_NAMES) & set(env)
    assert os.environ["STORAGE_S3_BUCKET"] == "x"       # the parent's env is not touched


# ---------------------------------------------------------------- worker-ref-consume.sh --post

def test_the_consume_wrapper_runs_the_post_checks_and_passes_the_exit_code_through(rig):
    r = rig.consume("--drain", "--post", "--plan", str(rig.plan))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[-1].startswith("drain post-merge: CLEAN |")
    rig.leak(LEAK_FOUND, rc=1)
    assert rig.consume("--post", "--plan", str(rig.plan)).returncode == 1
    rig.leak(LEAK_CLEAN)
    rig.suite("INCONCLUSIVE", 2)
    assert rig.consume("--post", "--plan", str(rig.plan), "--json").returncode == 2


def test_the_consume_wrapper_passes_json_through(rig):
    r = rig.consume("--drain", "--post", "--plan", str(rig.plan), "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["verdict"] == "CLEAN"


def test_post_without_a_plan_is_refused_on_the_non_verdict_code(rig):
    r = rig.consume("--drain", "--post")
    assert (r.returncode, r.stdout) == (4, "") and "REFUSED" in r.stderr and "--plan" in r.stderr


def test_post_and_landed_together_are_refused_not_silently_one_of_them(rig):
    r = rig.consume("--landed", "--post", "--plan", str(rig.plan))
    assert (r.returncode, r.stdout) == (4, "") and "REFUSED" in r.stderr


def test_a_missing_post_module_exits_on_the_non_verdict_code_not_pythons_two(rig):
    r = _run([BASH, CONSUME.as_posix(), "--repo", str(rig.repo), "--post", "--plan", str(rig.plan)],
             env={"WORKER_REF_POST_PY": str(rig.tools / "no_such_module.py")})
    assert (r.returncode, r.stdout) == (4, "") and "REFUSED" in r.stderr


def test_the_wrapper_default_for_the_post_module_is_the_real_sibling():
    src = CONSUME.read_text()
    assert 'POST_PY="${WORKER_REF_POST_PY:-$SCRIPT_DIR/worker_ref_drain_post.py}"' in src
    assert POST_PY.is_file()

# --- : the record audit compares the plan's HEAD with the commit the drain's merges produced ---------

JOURNAL = "agents/foxtrot/journal.jsonl"
DAY3 = '{"date": "2026-12-15", "goals_completed": ["g-1", "g-2", "g-3"]}\n'
DAY4 = '{"date": "2026-12-15", "goals_completed": ["g-1", "g-2", "g-3", "g-4"]}\n'
DAY2 = '{"date": "2026-12-15", "goals_completed": ["g-1", "g-2"]}\n'
# Stands in for merge_record_audit.py: it reads the journal at pre and at the post state it is handed (the working
# tree's committed state, HEAD, when given none) and calls any changed day row a LOSS, the way the real audit does
# for a row that is not byte-identical and not a superset it can prove.
POST_AWARE_AUDIT = (
    "import json, subprocess, sys\n"
    "a = sys.argv[1:]\n"
    "open(%r, 'w').write(' '.join(a))\n"
    "post = a[a.index('--post') + 1] if '--post' in a else 'HEAD'\n"
    "def row(ref):\n"
    "    return subprocess.run(['git', 'show', ref + ':" + JOURNAL + "'], capture_output=True, text=True).stdout\n"
    "lost = row(a[0]) != row(post)\n"
    "store = {'path': '" + JOURNAL + "', 'handler': 'journal', 'verdict': 'LOSS' if lost else 'CLEAN',"
    " 'alarm_count': 0, 'lost_rows': 1 if lost else 0}\n"
    "print(json.dumps({'scope': {'audited': 1, 'clean': 0 if lost else 1, 'skipped_absent_at_pre': 0,"
    " 'not_audited_non_jsonl': 0, 'loss': 1 if lost else 0}, 'stores': [store]}))\n"
    "sys.exit(1 if lost else 0)\n")


def _post_aware_rig(rig, tmp_path, later_row, merge_row=None, plan_tree="merge"):
    """pre has DAY3; the drain's merge commit (rig.head) holds merge_row (default: unchanged); a LATER commit, which
    the drain did not make, holds later_row. The plan's planned.tree is the merge commit's tree."""
    argv = (rig.tools / "audit.argv").as_posix()
    rig._script("audit.py", POST_AWARE_AUDIT % argv, "WORKER_REF_POST_AUDIT_PY")
    if merge_row is not None:
        _write_tree(rig.repo, {JOURNAL: merge_row})
        _git(rig.repo, "add", "-A")
        _git(rig.repo, "commit", "-q", "--amend", "--no-edit")
        rig.head = _git(rig.repo, "rev-parse", "HEAD")
    merged = rig.head
    tree = _git(rig.repo, "rev-parse", merged + "^{tree}")
    _write_tree(rig.repo, {JOURNAL: later_row})
    _git(rig.repo, "add", "-A")
    _git(rig.repo, "commit", "-q", "--allow-empty", "-m", "origin integrate: the owner extends its row")
    rig.health([_git(rig.repo, "rev-parse", "HEAD")] * 2)
    rig.write_plan({"planned": {"pre": rig.pre, "merge": [], "refused": [], "tree": tree if plan_tree == "merge" else plan_tree,
                                "verify_first": False}})
    return merged


def test_a_row_its_owner_extended_after_the_merges_is_not_a_loss(make, tmp_path):
    rig = make(pre_files={JOURNAL: DAY3})
    merged = _post_aware_rig(rig, tmp_path, later_row=DAY4)
    res = rig.run()
    assert "record-loss" not in codes(res) and status(res, "record audit") == "CLEAN"
    assert rig.argv("audit.argv") == "%s --json --post %s" % (rig.pre, merged)
    assert "landed merge " + merged[:12] in [c for c in res["checks"] if c["name"] == "record audit"][0]["detail"]


def test_a_merge_that_drops_a_row_is_still_a_stop(make, tmp_path):
    rig = make(pre_files={JOURNAL: DAY3})
    _post_aware_rig(rig, tmp_path, later_row=DAY2, merge_row=DAY2)
    res = rig.run()
    assert "record-loss" in codes(res) and status(res, "record audit") == "STOP"


def test_a_plan_that_names_no_tree_reads_the_working_tree_as_before(make, tmp_path):
    rig = make(pre_files={JOURNAL: DAY3})
    _post_aware_rig(rig, tmp_path, later_row=DAY4, plan_tree=None)
    res = rig.run()
    assert rig.argv("audit.argv") == "%s --json" % rig.pre
    assert "record-loss" in codes(res)
    assert "working tree" in [c for c in res["checks"] if c["name"] == "record audit"][0]["detail"]


def test_a_planned_tree_no_commit_carries_falls_back_to_the_working_tree(make, tmp_path):
    rig = make(pre_files={JOURNAL: DAY3})
    _post_aware_rig(rig, tmp_path, later_row=DAY3, plan_tree="e" * 40)
    rig.run()
    assert rig.argv("audit.argv") == "%s --json" % rig.pre


# ---------------------------------------------------------------- deletions: a referrer check, not a test ---

NAMED = {"core/scripts/x.sh": ["core/scripts/y.sh:3"]}


def test_a_deleted_file_still_named_is_its_own_reason_not_a_missing_test(rig):
    rig.suite("PASS_WITH_GAPS", 2, extra={"unmapped_files": [], "deleted_referrers": NAMED})
    res = rig.run()
    assert codes(res) == ["suite-deleted-referenced"]
    assert "core/scripts/y.sh:3" in reason(res, "suite-deleted-referenced")["text"]


def test_a_named_deletion_beside_an_untested_change_reports_both(rig):
    rig.suite("PASS_WITH_GAPS", 2, extra={"unmapped_files": ["core/scripts/orphan.py"], "deleted_referrers": NAMED})
    assert sorted(codes(rig.run())) == ["suite-deleted-referenced", "suite-gaps"]


def test_a_deletion_only_range_post_checks_clean_through_the_real_runner(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, pre_files={
        "pytest.ini": "[pytest]\ntestpaths =\n    core/scripts/tests\n",
        "core/scripts/run-scoped-suite.py": (SCRIPTS / "run-scoped-suite.py").read_text(encoding="utf-8"),
        "core/scripts/tests/test_keep.py": PASSING,
        "core/scripts/zz_gone.sh": "echo old\n"})
    _git(rig.repo, "rm", "-q", "core/scripts/zz_gone.sh")
    _git(rig.repo, "commit", "-q", "-m", "delete")
    rig.head = _git(rig.repo, "rev-parse", "HEAD")
    rig.health([rig.head, rig.head])
    rig._script("suite.sh", '#!/usr/bin/env bash\nexec "%s" core/scripts/run-scoped-suite.py "$@"\n' % sys.executable,
                "WORKER_REF_POST_SUITE_SH")
    res = rig.run()
    assert status(res, "scoped suite") == "CLEAN", res["reasons"]
    detail = next(c["detail"] for c in res["checks"] if c["name"] == "scoped suite")
    assert detail.startswith("PASS:")
