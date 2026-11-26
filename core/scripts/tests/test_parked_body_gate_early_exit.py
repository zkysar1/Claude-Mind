"""parked-body-gate.sh leaves in bash for a session that cannot be parked ().

The PreToolUse gate approves (empty stdout, exit 0) for every call whose session has no Body manifest or whose manifest does not read
body_state=parked, and that is nearly every call. The wrapper answers those in bash, before _paths.sh and Python: a call cost a
median 43.1 ms before and 5.2 ms after (g-115-14431: 300 interleaved calls each, a bound worker session, 2026-11-24). Pinned here, over a
throwaway project root built from the real scripts, row by row:

  * EQUIVALENCE. For every (manifest, payload) row the wrapper's stdout and exit status equal what parked-body-gate.py prints for the same
    payload on its own, the oracle. The parked rows really deny, so a wrapper that approved everything is red.
  * MECHANISM. A row the early exit takes starts no `python3` (a counting shim on PATH logs every launch) and writes nothing to stderr; a row it
    hands over starts exactly one. A shape the early exit must not take (a parked manifest, two manifests for one session, a first key that is
    not the session id) is pinned as handed over, so widening the exit shows up here even where both answers happen to agree.
  * MUTANTS. Each of four edits to a copy of the wrapper turns at least one row red.

The manifest rows are the production shape (body-manifest.py _render_manifest: single-quoted values). POSIX only (the shim is a shell script).
Run: py -3 -m pytest core/scripts/tests/test_parked_body_gate_early_exit.py -v
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the launch-counting shim is a shell script")

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
# What the wrapper sources and what the python body imports (computed with sys.modules, 2026-11-24). A missing file turns the parked rows
# from deny into approve, because the body fails open on an import error: the deny rows are what notice.
FILES = ("parked-body-gate.sh", "parked-body-gate.py", "_hook_stdin.sh", "_paths.sh", "_platform.sh", "_paths.py",
         "_session_binding.py", "_stdio.py", "hook_helpers.py")
PYTHON = shutil.which("python3") or sys.executable
AGENT = "tagent"
SID = "11111111-2222-3333-4444-555555555555"
OTHER_SID = "99999999-8888-7777-6666-555555555555"
WORK = "python3 scripts/next_plan_step.py --apply"            # work, not the park path
PARK_PATH = "bash core/scripts/body-manifest.sh read --sid x"  # the park path: the gate lets it through
PARKED = ("parked_at: '2026-11-24T19:00:00'\nlast_parked_at: '2026-11-24T19:00:00'\npark_next_poll_at: '2099-01-01T00:00:00'\n"
          "park_count: 0\n")


def _manifest(state="active", role="worker", extra="", sid=SID):
    return (f"unitKey: '{sid}'\nmindKey: '{AGENT}'\nenv_id: 'local'\nrole: '{role}'\nreducer_sid: 'remote'\nbody_state: '{state}'\n"
            f"started_at: '2026-11-20T10:00:00'\nforked_wm_hash: 'abc'\nremote_body: true\nmachine_id: 'cc-test'\n{extra}")


def _payload(tool="Bash", tool_input=None, sid=SID, compact=True):
    """The real envelope (session_id first, then transcript_path ending in .jsonl, cwd, permission_mode, hook_event_name, tool_name,
    tool_input, tool_use_id), serialised as the harness does: compact, non-ASCII left as it is."""
    doc = {"session_id": sid, "transcript_path": "/root/.claude/projects/p/abc.jsonl", "cwd": "/srv/acme", "permission_mode": "default",
           "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input or {"command": "ls -la"},
           "tool_use_id": "toolu_1"}
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":") if compact else None).encode()


class Rig:
    """A throwaway project root holding the scripts a hook run needs, a bound session and a launch counter."""

    def __init__(self, root, wrapper_text=None):
        self.root = root
        scripts = root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in FILES:
            shutil.copy(CORE_SCRIPTS / name, scripts / name)
        if wrapper_text is not None:
            (scripts / "parked-body-gate.sh").write_text(wrapper_text, encoding="utf-8")
        (root / "core" / "logs").mkdir()
        shim = root / "shim"
        shim.mkdir()
        (shim / "python3").write_text('#!/bin/sh\necho x >> "$PBG_COUNT_FILE"\nexec %s "$@"\n' % PYTHON, encoding="utf-8")
        (shim / "python3").chmod(0o755)
        self.count_file = root / "launches"
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("MIND_AGENT", "MIND_SID", "HOOK_STDIN_TIMEOUT_S", "CLAUDE_PROJECT_DIR")}
        self.env.update(PATH=f"{shim}{os.pathsep}{os.environ['PATH']}", PBG_COUNT_FILE=str(self.count_file))

    def sdir(self, sid=SID, agent=AGENT):
        return self.root / "agents" / agent / "sessions" / sid

    def bind(self, sid=SID, agent=AGENT):
        d = self.sdir(sid, agent)
        d.mkdir(parents=True, exist_ok=True)
        (self.root / "agents" / agent / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8", newline="")
        (d / "binding.yaml").write_text(f"session_id: {sid}\nagent: {agent}\nmode: autonomous\nstarted_at: '2026-01-01T00:00:00'\n"
                                        "started_by: test\n", encoding="utf-8", newline="")

    def manifest(self, text, sid=SID, agent=AGENT):
        (self.sdir(sid, agent) / "body-manifest.yaml").write_bytes(text.encode("utf-8") if isinstance(text, str) else text)

    def run(self, payload, *args, wrapper=True):
        """(stdout, rc, stderr, python launches). wrapper=False runs the python body directly: the oracle."""
        self.count_file.write_text("", encoding="utf-8")
        if wrapper:
            cmd = [BASH, str(self.root / "core" / "scripts" / "parked-body-gate.sh"), *args]
        else:
            cmd = [PYTHON, str(self.root / "core" / "scripts" / "parked-body-gate.py"), *args]
        r = subprocess.run(cmd, input=payload, capture_output=True, cwd=str(self.root), env=self.env, timeout=60)
        launches = len(self.count_file.read_text(encoding="utf-8").split())
        return r.stdout, r.returncode, r.stderr, launches


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.bind()
    return r


def _two_manifests(r):
    """One binding (tagent) and two manifests for the session, the second parked under another agent: the early exit cannot tell which
    one Python would read, so it hands over (a second binding would hand over for another reason, so that file is removed)."""
    other = "otheragent"
    r.bind(SID, other)
    (r.sdir(SID, other) / "binding.yaml").unlink()
    r.manifest(_manifest("parked", extra=PARKED), SID, other)
    r.manifest(_manifest())


def _stamp(r, text="2026-11-24T19:30:00\n"):
    (r.sdir() / "operator-input-at").write_text(text, encoding="utf-8")


def _big(kind):
    """A 2 MB payload: the bound read, the here-string put-back and the early exit must all cope with a big Write."""
    return _payload(kind, {"file_path": "/srv/acme/big.txt", "content": "0123456789" * 200_000})


# (id, manifest text or None, setup callable or None, payload bytes, expected decision, taken by the early exit)
def _rows():
    parked = _manifest("parked", extra=PARKED)
    work = _payload(tool_input={"command": WORK})
    unbound = "ffffffff-0000-1111-2222-333333333333"
    return [
        ("active_worker", _manifest(), None, _payload(), "approve", True),
        ("active_worker_spaced_json", _manifest(), None, _payload(compact=False), "approve", True),
        ("active_reducer", _manifest(role="reducer"), None, _payload(), "approve", True),
        ("active_plain_scalar", _manifest().replace("'active'", "active"), None, _payload(), "approve", True),
        ("active_write_tool", _manifest(), None, _payload("Write", {"file_path": "/srv/acme/a.txt", "content": "hi"}), "approve", True),
        ("active_non_ascii_command", _manifest(), None, _payload(tool_input={"command": "echo é ü — ✓ 日本語"}), "approve", True),
        ("active_big_write", _manifest(), None, _big("Write"), "approve", True),
        ("no_manifest_bound", None, None, _payload(), "approve", True),
        ("manifest_is_a_directory", None, lambda r: (r.sdir() / "body-manifest.yaml").mkdir(), _payload(), "approve", True),
        ("manifest_is_a_dangling_symlink", None, lambda r: (r.sdir() / "body-manifest.yaml").symlink_to("nowhere"), _payload(), "approve", True),
        ("invalid_yaml_active", _manifest() + ": : [\n", None, _payload(), "approve", True),
        ("empty_payload", _manifest("parked", extra=PARKED), None, b"", "approve", True),
        # --- handed to Python, which decides ---
        ("parked_work_is_denied", parked, None, work, "deny", False),
        ("parked_write_is_denied", parked, None, _payload("Write", {"file_path": "/srv/acme/a.txt", "content": "hi"}), "deny", False),
        ("parked_edit_is_denied", parked, None, _payload("Edit", {"file_path": "/srv/acme/a.txt", "old_string": "a", "new_string": "b"}),
         "deny", False),
        ("parked_park_path_passes", parked, None, _payload(tool_input={"command": PARK_PATH}), "approve", False),
        ("parked_lone_echo_passes_while_not_due", parked, None, _payload(tool_input={"command": "echo parked"}), "approve", False),
        ("parked_echo_is_denied_once_due", _manifest("parked", extra=PARKED.replace("2099-01-01", "2000-01-01")), None,
         _payload(tool_input={"command": "echo parked"}), "deny", False),
        ("parked_operator_stamp_opens_the_gate", parked, _stamp, work, "approve", False),
        ("parked_operator_stamp_older_than_the_park", parked, lambda r: _stamp(r, "2026-11-24T18:00:00\n"), work, "deny", False),
        ("parked_repoll_opened_since_the_park", _manifest("parked", extra=PARKED + "repoll_opened_at: '2026-11-24T19:10:00'\n"), None, work,
         "approve", False),
        ("parked_non_worker_role", _manifest("parked", role="reducer", extra=PARKED), None, work, "approve", False),
        ("parked_untimeable_fails_open", _manifest("parked"), None, work, "approve", False),
        ("parked_double_quoted", parked.replace("'parked'", '"parked"'), None, work, "deny", False),
        ("parked_plain_scalar", parked.replace("'parked'", "parked"), None, work, "deny", False),
        ("other_case_is_not_parked", parked.replace("'parked'", "'Parked'"), None, work, "approve", False),
        ("parked_big_write_is_denied", parked, None, _big("Write"), "deny", False),
        ("parked_non_ascii_command_is_denied", parked, None, _payload(tool_input={"command": "echo é — ✓ && " + WORK}), "deny", False),
        ("invalid_yaml_parked_fails_open", parked + ": : [\n", None, work, "approve", False),
        ("empty_manifest", "", None, work, "approve", False),
        ("list_manifest", "- a\n- b\n", None, work, "approve", False),
        ("active_with_crlf", _manifest().replace("\n", "\r\n"), None, _payload(), "approve", False),
        ("active_with_trailing_space", _manifest().replace("'active'", "'active' "), None, _payload(), "approve", False),
        ("state_twice_parked_then_active", parked + "body_state: 'active'\n", None, work, "approve", False),
        ("state_twice_active_then_parked", _manifest() + PARKED + "body_state: 'parked'\n", None, work, "deny", False),
        ("nested_state_is_not_the_state", _manifest() + "note:\n  body_state: 'parked'\n", None, _payload(), "approve", True),
        ("two_manifests_for_one_session", None, _two_manifests, _payload(), "approve", False),
        ("unbound_session", None, None, _payload(sid=unbound), "approve", False),
        ("long_manifest_is_handed_over", _manifest() + "".join(f"extra_{i}: 'v'\n" for i in range(80)), None, _payload(), "approve", False),
        ("non_uuid_session_active_is_handed_over", None,
         lambda r: (r.bind("parked-gate-test-sid-001"), r.manifest(_manifest(sid="parked-gate-test-sid-001"), "parked-gate-test-sid-001")),
         _payload(sid="parked-gate-test-sid-001"), "approve", False),
        ("non_uuid_session_parked", None,
         lambda r: (r.bind("parked-gate-test-sid-001"), r.manifest(parked, "parked-gate-test-sid-001")), work.replace(SID.encode(), b"parked-gate-test-sid-001"),
         "deny", False),
        ("first_key_is_not_the_session_id", parked, None,
         json.dumps({"tool_name": "Bash", "session_id": SID, "tool_input": {"command": WORK}}).encode(), "deny", False),
        ("nested_session_id_key_before_the_real_one", parked,
         lambda r: (r.bind(OTHER_SID), r.manifest(_manifest(sid=OTHER_SID), OTHER_SID)),
         json.dumps({"tool_name": "Bash", "tool_input": {"command": WORK, "session_id": OTHER_SID}, "session_id": SID}).encode(),
         "deny", False),
        ("malformed_json", _manifest("parked", extra=PARKED), None, b'{"session_id": "' + SID.encode() + b'", "tool_name": "Bash", "tool_in',
         "approve", False),
    ]


ROWS = _rows()
IDS = [row[0] for row in ROWS]


def _expect(decision, out):
    return (b'"permissionDecision": "deny"' in out) if decision == "deny" else out == b""


def _check(rig_, row):
    """The disagreements of one row, as strings: [] when the wrapper behaves as the row pins."""
    _, manifest, setup, payload, decision, early = row
    if manifest is not None:
        rig_.manifest(manifest)
    if setup is not None:
        setup(rig_)
    oracle_out, oracle_rc, _, _ = rig_.run(payload, wrapper=False)
    out, rc, err, launches = rig_.run(payload)
    bad = []
    if not _expect(decision, oracle_out):
        bad.append(f"the oracle itself did not {decision}: {oracle_out[:160]!r}")
    if (out, rc) != (oracle_out, oracle_rc):
        bad.append(f"wrapper {(out[:160], rc)!r} != oracle {(oracle_out[:160], oracle_rc)!r}")
    if early and (launches != 0 or err):
        bad.append(f"the early exit was pinned and python started {launches} time(s) / stderr {err[:120]!r}")
    if not early and launches != 1:
        bad.append(f"the row is pinned as handed to python and it started {launches} time(s)")
    return bad


@pytest.mark.parametrize("row", ROWS, ids=IDS)
def test_wrapper_decides_as_the_python_body_does(rig, row):
    assert _check(rig, row) == []


def test_the_wrapper_is_still_valid_bash():
    # A parse error would exit 2, which a PreToolUse hook reads as a block: on every tool call of every session on the box.
    r = subprocess.run([BASH, "-n", str(CORE_SCRIPTS / "parked-body-gate.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_the_rows_cover_both_decisions_and_both_paths():
    assert {row[4] for row in ROWS} == {"approve", "deny"}
    assert {row[5] for row in ROWS} == {True, False}
    assert len(set(IDS)) == len(IDS)


def test_stamp_mode_still_stamps_an_operator_command_and_still_skips_an_ordinary_prompt(rig):
    rig.manifest(_manifest())
    ordinary = json.dumps({"session_id": SID, "prompt": "please continue"}).encode()
    operator = json.dumps({"session_id": SID, "prompt": "/start alpha"}).encode()
    out, rc, err, launches = rig.run(ordinary, "stamp")
    assert (out, rc, launches) == (b"", 0, 0)
    assert not (rig.sdir() / "operator-input-at").exists()
    out, rc, err, launches = rig.run(operator, "stamp")
    assert (out, rc, launches) == (b"", 0, 1)
    assert (rig.sdir() / "operator-input-at").is_file()


# --------------------------------------------------------------------------------------------------------------------------------
# mutants: each edit to a copy of the wrapper must turn a named row red
# --------------------------------------------------------------------------------------------------------------------------------
# name -> (text in the wrapper, its mutation, the row that must turn red)
MUTANTS = {
    # approve on any manifest that has one body_state line, whatever it says: a parked Body would pass
    "state_not_read": ("\"body_state: 'active'\"|\"body_state: active\") return 0 ;;", "*) return 0 ;;", "parked_work_is_denied"),
    # a session with a manifest is never parked
    "manifest_ignored": ('[ "$_n" -eq 0 ] && return 0', 'return 0', "parked_work_is_denied"),
    # the binding no longer proves the layout, so an unbound session leaves early
    "binding_not_required": ('[ "$_n" -eq 1 ] || return 1\n    _n=0', '_n=0', "unbound_session"),
    # the session id is taken from anywhere in the head of the payload, not from its first key
    "first_key_not_anchored": ("_re='^[[:space:]]*\\{[[:space:]]*\"session_id\"", "_re='\"session_id\"",
                               "nested_session_id_key_before_the_real_one"),
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_each_mutant_turns_its_row_red(tmp_path, name):
    old, new, row_id = MUTANTS[name]
    text = (CORE_SCRIPTS / "parked-body-gate.sh").read_text(encoding="utf-8")
    assert text.count(old) == 1, f"mutant {name}: anchor found {text.count(old)} times"
    row = ROWS[IDS.index(row_id)]
    clean = Rig(tmp_path / "clean")
    clean.bind()
    assert _check(clean, row) == [], "the row is red on the real wrapper"
    mutant = Rig(tmp_path / "mutant", wrapper_text=text.replace(old, new))
    mutant.bind()
    assert _check(mutant, row), f"mutant {name} left row {row_id} green: it does not pin what the edit broke"


# --------------------------------------------------------------------------------------------------------------------------------
# the inlined constants are a registered sync site (check-agents-parent-dir-sync.py)
# --------------------------------------------------------------------------------------------------------------------------------
CHECKER = CORE_SCRIPTS / "check-agents-parent-dir-sync.py"
SITE = "core/scripts/parked-body-gate.sh"


def _checker_sites():
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_agents_parent_dir_sync", CHECKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.CANON_PATH, mod.SITES


def _staged_checker_tree(tmp_path):
    """The checker plus every file it reads, copied under a scratch root, so a site can be mutated without touching the real one."""
    canon, sites = _checker_sites()
    real_root = CORE_SCRIPTS.parent.parent
    root = tmp_path / "sync-root"
    for rel in [canon, "core/scripts/check-agents-parent-dir-sync.py", *[path for path, _ in sites]]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(real_root / rel, root / rel)
    return root


def _run_checker(root):
    p = subprocess.run([sys.executable, str(root / "core/scripts/check-agents-parent-dir-sync.py")],
                       capture_output=True, text=True, timeout=60)
    return p.stdout, p.returncode


def test_the_script_is_a_registered_sync_site_for_both_constants():
    _, sites = _checker_sites()
    entry = dict(sites).get(SITE)
    assert entry is not None, f"{SITE} inlines _APD and _SDN by hand and must be in check-agents-parent-dir-sync.py SITES"
    assert {key for _, key in entry} == {"AGENTS_PARENT_DIR", "SESSIONS_DIRNAME"}


def test_the_checker_passes_on_a_staged_copy_of_the_real_tree(tmp_path):
    # the control for the mutants below: a drift reported there is the mutation's, not another site's
    out, rc = _run_checker(_staged_checker_tree(tmp_path))
    assert rc == 0 and out.startswith("PASS: all "), out


@pytest.mark.parametrize("constant,drifted,expect", [
    ("_APD", "agentz", 'AGENTS_PARENT_DIR="agentz" drifted'),
    ("_SDN", "runs", 'SESSIONS_DIRNAME="runs" drifted'),
], ids=["apd-drifted", "sdn-drifted"])
def test_the_checker_catches_a_drifted_constant_in_the_script(tmp_path, constant, drifted, expect):
    import re
    root = _staged_checker_tree(tmp_path)
    path = root / SITE
    mutated, n = re.subn(rf'^{constant}="[^"]*"', f'{constant}="{drifted}"', path.read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert n == 1
    path.write_text(mutated, encoding="utf-8", newline="")
    out, rc = _run_checker(root)
    assert rc == 1 and SITE in out and expect in out, out
