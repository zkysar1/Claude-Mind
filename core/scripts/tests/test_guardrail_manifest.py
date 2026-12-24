"""Tests for guardrail_manifest.build — the prime/worker-loop guardrail id manifest.

The property under test is the SAFETY FLOOR, not the byte saving: every guardrail
id present in `guardrails-read.sh --summary` must appear in the manifest exactly
once. guard-841 forbids substituting a ranked slice for the 100%-coverage index,
so a manifest that silently drops a record is the one failure that matters.
"""
import importlib.util
import io
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

import pytest

# conftest.py puts this dir on sys.path for collected tests; the insert keeps a
# direct `py -3 <file>` invocation working too (see _bash_helpers docstring).
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

_SPEC = importlib.util.spec_from_file_location(
    "guardrail_manifest",
    pathlib.Path(__file__).resolve().parents[1] / "guardrail_manifest.py",
)
gm = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gm)


def build(text):
    return gm.build(io.StringIO(text))


_ROW_RE = re.compile(r"^\[[^\]]+\] \(\d+\) (.*)$")


def listed_ids(text):
    """Every id the category rows list, in order, as FULL ids ().

    A row writes an id of the shape prefix-plus-digits as the digits alone, so a
    reader recovers it by putting the prefix back; any other entry is already a
    full id. The tests read rows the way a reader does, which is what makes
    'every id survives' a claim about ids and not about substrings."""
    out = []
    for ln in text.split("\n"):
        m = _ROW_RE.match(ln)
        if m:
            out.extend(
                gm.ID_PREFIX + tok if tok.isdigit() else tok for tok in m.group(1).split()
            )
    return out


def test_every_id_survives():
    src = "\n".join(
        "guard-{:03d}: [cat-{}] some rule text here".format(i, i % 7) for i in range(1, 201)
    )
    text, count, ncats, bad, cont = build(src)
    assert count == 200
    assert ncats == 7
    assert bad == [] and cont == 0
    # Exactly once each: a sorted-list comparison fails on a missing id AND on a repeat.
    assert sorted(listed_ids(text)) == ["guard-{:03d}".format(i) for i in range(1, 201)]


def test_no_rule_text_leaks_into_the_manifest():
    text, _, _, _, _ = build("guard-001: [alpha] SECRET_RULE_BODY should not appear\n")
    assert listed_ids(text) == ["guard-001"]
    assert "SECRET_RULE_BODY" not in text


def test_ids_are_grouped_under_their_category_with_a_count():
    text, _, _, _, _ = build(
        "guard-001: [alpha] a\nguard-002: [beta] b\nguard-003: [alpha] c\n"
    )
    lines = {ln.split("]")[0].lstrip("["): ln for ln in text.strip().split("\n")}
    assert "(2) 001 003" in lines["alpha"]
    assert "(1) 002" in lines["beta"]


def test_a_row_writes_each_id_without_the_shared_prefix():
    """: the prefix is the same six bytes on every id, so a row carries
    none of them. Zero-padding survives, because the row keeps the id's own digits."""
    text, _, _, _, _ = build("guard-007: [alpha] a\nguard-4521: [alpha] b\n")
    assert text == "[alpha] (2) 007 4521\n"
    assert gm.ID_PREFIX not in text


def test_an_id_of_any_other_shape_is_emitted_unchanged():
    """Only prefix-plus-digits is shortened, which is the one shape the store
    admits (its validator requires ^guard- then digits). If an id of another shape
    lost its prefix, the reader's rule ('a bare number N is guard-N') could not
    put it back correctly, so every other shape passes through as written."""
    text, count, _, bad, _ = build(
        "rule-7: [alpha] no prefix\n"
        "guard-12b: [alpha] digits then a letter\n"
        "guard-: [alpha] the prefix alone\n"
    )
    assert count == 3 and bad == []
    assert text == "[alpha] (3) rule-7 guard-12b guard-\n"
    assert gm.short_id("guard-0042") == "0042"
    for unchanged in ("rule-7", "guard-12b", "guard-", "guard-4 2", "GUARD-42", "guard-٤"):
        assert gm.short_id(unchanged) == unchanged


def test_categories_are_sorted_so_output_is_stable():
    text, _, _, _, _ = build("guard-001: [zulu] z\nguard-002: [alpha] a\n")
    assert text.index("[alpha]") < text.index("[zulu]")


def test_wrapped_rule_text_is_folded_not_dropped_and_not_fatal():
    """--summary is NOT strictly one line per record: a rule containing an embedded
    newline wraps. Measured 2026-08-19: 3 of 4,102 lines. The continuation carries
    no id, so it belongs to the record above it — counted, never fatal."""
    text, count, _, bad, cont = build(
        "guard-001: [alpha] first half of the rule\n"
        "second half with no id or bracket\n"
        "guard-002: [beta] b\n"
    )
    assert count == 2, "the wrap must not be counted as a third record"
    assert cont == 1
    assert bad == [], "a wrap is normal input, not garbage"
    assert listed_ids(text) == ["guard-001", "guard-002"]


def test_leading_garbage_has_no_record_to_attach_to_and_IS_reported():
    """A non-matching line with nothing above it cannot be a wrap. Reporting it is
    what stops a malformed corpus from silently yielding a thin manifest."""
    _, _, _, bad, _ = build("TOTAL GARBAGE\nguard-001: [alpha] a\n")
    assert len(bad) == 1


def test_colon_after_the_id_is_optional():
    a, _, _, _, _ = build("guard-001: [alpha] a\n")
    b, _, _, _, _ = build("guard-001 [alpha] a\n")
    assert a == b


def test_empty_input_yields_zero_records_so_the_caller_can_refuse():
    text, count, ncats, bad, cont = build("")
    assert count == 0 and ncats == 0 and text == "" and bad == [] and cont == 0


def test_blank_lines_are_ignored_without_being_treated_as_wraps():
    _, count, _, bad, cont = build("guard-001: [alpha] a\n\n   \nguard-002: [alpha] b\n")
    assert count == 2 and cont == 0 and bad == []


@pytest.mark.parametrize("width", [1, 80, 400])
def test_manifest_size_is_independent_of_rule_text_length(width):
    """The whole point: manifest bytes track RECORD COUNT, not text volume — which
    is why the fix survives growth that per-line compression could not."""
    text, _, _, _, _ = build("guard-001: [alpha] {}\n".format("x" * width))
    assert text == "[alpha] (1) 001\n"


# ── wrapper (guardrail-manifest.sh) ──────────────────────────────────────────
# The tests above exercise build() in isolation. This one runs the SHELL WRAPPER
# as a subprocess, because the one defect that reached production lived there and
# not in the transformer ( fresh-eyes, 2026-08-19).

_WRAPPER = pathlib.Path(__file__).resolve().parents[1] / "guardrail-manifest.sh"


def _fake_reader_env(tmp_path, stderr_line, stdout_lines, rc=0):
    """Stand up a tmp SCRIPT_DIR holding the real wrapper + transformer beside a
    FAKE guardrails-read.sh. The wrapper resolves everything off its own location,
    so copying it is what makes this hermetic — no daemon, no live store."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    for real in (_WRAPPER, _WRAPPER.parent / "guardrail_manifest.py", _WRAPPER.parent / "storage_backend.py"):
        shutil.copy(real, tmp_path / real.name)
    (tmp_path / "_paths.sh").write_text("# stub: the wrapper sources this; nothing here is used\n")
    reader = tmp_path / "guardrails-read.sh"
    body = "#!/usr/bin/env bash\n"
    if stderr_line:
        body += 'echo {} >&2\n'.format(shlex.quote(stderr_line))
    for ln in stdout_lines:
        body += "echo {}\n".format(shlex.quote(ln))
    body += "exit {}\n".format(rc)
    reader.write_text(body)
    reader.chmod(0o755)
    return tmp_path / _WRAPPER.name


def _run(script, tmp_path):
    # guard-580: never a bare "bash" argv[0] (System32 WSL on win32 hangs).
    # guard-581: pass the script path via .as_posix(), never str(WindowsPath).
    env = dict(os.environ, STORAGE_BACKEND="local")  # guard-955
    return subprocess.run(
        [BASH, pathlib.Path(script).as_posix()], cwd=str(tmp_path), env=env,
        capture_output=True, text=True, timeout=60,
    )


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
def test_wrapper_does_not_merge_stderr_into_the_parsed_payload(tmp_path):
    """REGRESSION (guard-1963 / guard-659 / guard-1675). The wrapper captures
    guardrails-read.sh's stdout as a PAYLOAD the transformer parses. Capturing it
    with `2>&1` folds any stderr diagnostic into that payload — and _runtime.sh
    emits `[runtime] WARNING: daemon is running stale code ...` on stderr while
    still returning rc=0, a state that arises right after every framework commit.
    With the merge, the warning lands first, the transformer sees a leading
    unparseable line with nothing above it, and REFUSES: prime and worker-loop get
    no guardrail index at all. Re-adding `2>&1` to the wrapper reddens this test."""
    warning = "[runtime] WARNING: daemon is running stale code (sha abc12345, on-disk def67890)."
    script = _fake_reader_env(
        tmp_path, warning,
        ["guard-001: [alpha] a real rule", "guard-002: [beta] another real rule"],
    )
    r = _run(script, tmp_path)
    assert r.returncode == 0, "wrapper refused a healthy read: {!r}".format(r.stderr)
    assert listed_ids(r.stdout) == ["guard-001", "guard-002"]
    assert "[runtime]" not in r.stdout, "stderr leaked into the manifest payload"
    assert "[runtime]" in r.stderr, "the warning must stay VISIBLE — 2>/dev/null is not the fix (guard-659 refinement)"


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
def test_wrapper_refuses_when_the_reader_fails_and_when_it_returns_empty(tmp_path):
    """Both refusal branches. An empty index reads as HEALTHY downstream, so an
    empty-with-rc-0 read must exit non-zero rather than emit an empty manifest."""
    failed = _fake_reader_env(tmp_path / "a", "boom: daemon unreachable", [], rc=1)
    r = _run(failed, tmp_path / "a")
    assert r.returncode != 0 and "not emitting a manifest" in r.stderr

    empty = _fake_reader_env(tmp_path / "b", "", [], rc=0)
    r = _run(empty, tmp_path / "b")
    assert r.returncode != 0 and "refusing to emit an empty manifest" in r.stderr


def _run_in_world(tmp_path, store_text, *args, backend="local"):
    """The wrapper over a reader that answers nothing with rc 0, in a world whose store
    holds `store_text` (None: the world has no such file)."""
    script = _fake_reader_env(tmp_path, "", [], rc=0)
    world = tmp_path / "world"
    world.mkdir()
    if store_text is not None:
        (world / "guardrails.jsonl").write_text(store_text)
    env = dict(os.environ, STORAGE_BACKEND=backend, WORLD_DIR=world.as_posix())
    return subprocess.run(
        [BASH, pathlib.Path(script).as_posix(), *args], cwd=str(tmp_path), env=env,
        capture_output=True, text=True, timeout=60,
    )


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
@pytest.mark.parametrize("args", [(), ("--critical-only",), ("--session-delta",)])
def test_a_world_with_no_rule_yet_says_so_and_ends_in_0(tmp_path, args):
    """A new world starts with an empty store, and /prime reads this index at its first
    boot: with exit 1 that boot met an error in a home where nothing was wrong."""
    r = _run_in_world(tmp_path, "", *args)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("GUARDRAILS: none yet.")
    assert listed_ids(r.stdout) == [] and r.stderr == ""


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
@pytest.mark.parametrize("store_text, args, backend", [
    pytest.param('{"id": "guard-001", "status": "active"}\n', (), "local", id="the store holds a rule"),
    pytest.param(None, (), "local", id="the world has no store file"),
    pytest.param("", (), "own-cloud", id="the file is only a mirror"),
    pytest.param("", ("--assert-total", "3"), "local", id="the caller asserts a total"),
    pytest.param("", ("--assert-total=3",), "local", id="the caller asserts a total in one word"),
])
def test_an_empty_answer_still_refuses_unless_the_store_itself_is_empty(
        tmp_path, store_text, args, backend):
    r = _run_in_world(tmp_path, store_text, *args, backend=backend)
    assert r.returncode == 1 and r.stdout == ""
    assert "refusing to emit an empty manifest" in r.stderr


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
@pytest.mark.parametrize("trace, text", [
    pytest.param(".history/snapshots/guardrails.jsonl/t.yaml", "x", id="a snapshot of the store"),
    pytest.param("changelog.jsonl", '{"agent": "a", "file": "guardrails.jsonl", "action": "edit"}\n', id="a changelog row"),
])
def test_an_empty_store_that_was_ever_written_has_lost_its_rules(tmp_path, trace, text):
    """A new world's store and a store cut to 0 bytes look alike. What a write leaves behind
    tells them apart: lost rules must never read as "none yet"."""
    script = _fake_reader_env(tmp_path, "", [], rc=0)
    world = tmp_path / "world"
    (world / trace).parent.mkdir(parents=True)
    (world / "guardrails.jsonl").write_text("")
    env = dict(os.environ, STORAGE_BACKEND="local", WORLD_DIR=world.as_posix())
    call = dict(cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60)
    if trace == "changelog.jsonl":
        assert subprocess.run([BASH, pathlib.Path(script).as_posix()], **call).returncode == 0, "control: a new world"
    (world / trace).write_text(text)
    r = subprocess.run([BASH, pathlib.Path(script).as_posix()], **call)
    assert r.returncode == 1 and r.stdout == ""


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
@pytest.mark.parametrize("backend, rc", [("own-cloud", 1), ("local", 0)])
def test_the_backend_is_read_where_the_daemon_reads_it(tmp_path, backend, rc):
    """An own-cloud box names its backend in .env.local, and an agent's shell does not carry it."""
    scripts = tmp_path / "core" / "scripts"
    script = _fake_reader_env(scripts, "", [], rc=0)
    (tmp_path / ".env.local").write_text("STORAGE_BACKEND=%s\n" % backend)
    (tmp_path / "world").mkdir()
    (tmp_path / "world" / "guardrails.jsonl").write_text("")
    env = {k: v for k, v in os.environ.items() if k != "STORAGE_BACKEND"}
    env.update(WORLD_DIR=(tmp_path / "world").as_posix(), ENV_BOOTSTRAP_ALLOW_PYTEST="1")
    r = subprocess.run([BASH, pathlib.Path(script).as_posix()], cwd=str(tmp_path), env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == rc, r.stderr


# ── : emit-time budget enforcement ─────────────────────────────────
# The budget lived in prose with no gate and the first breach reached 3.2x over
# in silence. These pin the WARN-never-refuse contract with the REAL constants
# (no monkeypatch): a 20,000-id corpus genuinely exceeds the 100,000-byte
# threshold (40k tokens x 2.5 B/token), a 200-id corpus genuinely does not.
# The corpus was 9,000 ids until  stopped writing the shared prefix on
# every id: at 6 B per five-digit id instead of 12, 9,000 ids are 54 KB and no
# longer breach, so the breach case needs 20,000 (120 KB).


def _run_main(monkeypatch, capsys, src, argv=None):
    monkeypatch.setattr(sys, "stdin", io.StringIO(src))
    monkeypatch.setattr(sys, "argv", ["guardrail_manifest.py"] + (argv or []))
    rc = gm.main()
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_over_budget_warns_loudly_but_never_refuses(monkeypatch, capsys):
    src = "\n".join(
        "guard-{:05d}: [cat-{}] rule text".format(i, i % 5) for i in range(1, 20001)
    )
    rc, out, err = _run_main(monkeypatch, capsys, src)
    assert rc == 0, "WARN-never-refuse: an absent index is worse than an oversized one"
    assert "BUDGET BREACH" in err
    # Denominators travel with the estimate (guard-2529/guard-2129 class).
    assert "20000 records" in err
    assert str(gm.BUDGET_TOKENS) in err
    # The manifest itself is still complete — coverage floor unaffected.
    assert sorted(listed_ids(out)) == ["guard-{:05d}".format(i) for i in range(1, 20001)]


def test_the_prefix_drop_is_what_keeps_a_nine_thousand_id_corpus_under_budget(monkeypatch, capsys):
    """The saving, pinned with the real constants. 9,000 five-digit ids breached the
    budget while each row carried the prefix (12 B per id, 108 KB). Without it the
    same corpus is 54 KB and emits no warning."""
    src = "\n".join(
        "guard-{:05d}: [cat-{}] rule text".format(i, i % 5) for i in range(1, 9001)
    )
    rc, out, err = _run_main(monkeypatch, capsys, src)
    assert rc == 0 and "BUDGET BREACH" not in err
    assert len(listed_ids(out)) == 9000
    with_prefix = len(out.encode("utf-8")) + 9000 * len(gm.ID_PREFIX)
    assert with_prefix / gm.ID_DENSE_BYTES_PER_TOKEN > gm.BUDGET_TOKENS, (
        "the control: the same rows WITH the prefix would have breached")


def test_under_budget_is_silent(monkeypatch, capsys):
    src = "\n".join(
        "guard-{:03d}: [cat-{}] rule text".format(i, i % 5) for i in range(1, 201)
    )
    rc, out, err = _run_main(monkeypatch, capsys, src)
    assert rc == 0
    assert "BUDGET BREACH" not in err, "a warning that always fires is noise, not a gate"


def test_stats_line_carries_token_estimate_and_budget(monkeypatch, capsys):
    src = "guard-001: [alpha] rule\n"
    rc, out, err = _run_main(monkeypatch, capsys, src, argv=["--stats"])
    assert rc == 0
    assert "est tokens" in err and str(gm.BUDGET_TOKENS) in err


# ── : CRITICAL always-load core ────────────────────────────────────
# The id manifest realizes the coverage floor but loads NO rule text — including
# for the CRITICAL tier, whose admission rule (prime-store-load-budget.md) is
# precisely that the trigger zone is not self-announcing, so expand-on-demand
# structurally cannot cover it. These pin the section's three contracts: rules
# render IN FULL above the manifest, the ids STAY in the rollup (assert-total
# untouched), and any failure DEGRADES to yesterday's shape — never refuses.


def test_critical_rules_render_in_full_above_the_id_manifest(monkeypatch, capsys, tmp_path):
    crit = tmp_path / "crit.json"
    crit.write_text(json.dumps([
        {"id": "guard-002", "category": "beta", "rule": "FULL RULE TEXT TWO"},
        {"id": "guard-001", "category": "alpha", "rule": "FULL RULE TEXT ONE"},
    ]))
    src = "guard-001: [alpha] a\nguard-002: [beta] b\nguard-003: [alpha] c\n"
    rc, out, err = _run_main(
        monkeypatch, capsys, src,
        argv=["--critical-json-file", str(crit), "--stats", "--assert-total", "3"],
    )
    assert rc == 0
    assert "=== CRITICAL guardrails (2)" in out
    # Full rule text, sorted by id, ABOVE the rollup.
    assert out.index("FULL RULE TEXT ONE") < out.index("FULL RULE TEXT TWO")
    assert out.index("=== CRITICAL") < out.index("[alpha] (2)")
    # The legend that explains the rows' short ids sits directly above them,
    # below the CRITICAL section (whose ids are written in full).
    assert out.index("FULL RULE TEXT TWO") < out.index(gm.ID_LEGEND) < out.index("[alpha] (2)")
    assert out.count(gm.ID_LEGEND) == 1
    # The ids ALSO stay in the rollup — the coverage floor and --assert-total
    # semantics are untouched by the section (it is additive, not a filter).
    assert "[alpha] (2) 001 003" in out
    assert listed_ids(out) == ["guard-001", "guard-003", "guard-002"]
    assert "2 CRITICAL rule(s) in full" in err


def test_malformed_critical_file_degrades_with_a_warn_and_never_refuses(monkeypatch, capsys, tmp_path):
    """The asymmetry with build()'s refusals is deliberate: those guard the
    id-coverage floor; this section is additive, and its absence is exactly
    yesterday's behavior — so failures WARN and degrade, never rc!=0."""
    crit = tmp_path / "crit.json"
    crit.write_text("NOT JSON {{{")
    src = "guard-001: [alpha] a\n"
    rc, out, err = _run_main(monkeypatch, capsys, src, argv=["--critical-json-file", str(crit)])
    assert rc == 0
    assert "=== CRITICAL" not in out
    assert listed_ids(out) == ["guard-001"], "the id manifest must be intact"
    assert "CRITICAL section unavailable" in err

    rc, out, err = _run_main(
        monkeypatch, capsys, src,
        argv=["--critical-json-file", str(tmp_path / "does-not-exist.json")],
    )
    assert rc == 0 and listed_ids(out) == ["guard-001"] and "CRITICAL section unavailable" in err


def test_empty_critical_list_emits_no_section_and_no_warning(monkeypatch, capsys, tmp_path):
    crit = tmp_path / "crit.json"
    crit.write_text("[]")
    rc, out, err = _run_main(
        monkeypatch, capsys, "guard-001: [alpha] a\n",
        argv=["--critical-json-file", str(crit), "--stats"],
    )
    assert rc == 0
    assert "=== CRITICAL" not in out
    assert "CRITICAL section unavailable" not in err, "a clean zero is not a failure"
    assert "0 CRITICAL rule(s) in full" in err


def test_budget_accounting_covers_the_critical_section_bytes(monkeypatch, capsys, tmp_path):
    """Prime pays for every byte on stdout — a critical section that pushed the
    payload over budget while the rollup alone sat under it must still warn."""
    crit = tmp_path / "crit.json"
    crit.write_text(json.dumps(
        [{"id": "guard-001", "category": "alpha", "rule": "x" * 120_000}]
    ))
    src = "guard-001: [alpha] a\n"
    rc, out, err = _run_main(monkeypatch, capsys, src, argv=["--critical-json-file", str(crit)])
    assert rc == 0
    assert "BUDGET BREACH" in err


# ── wrapper: the --severity CRITICAL fetch () ──────────────────────


def _branching_reader_env(tmp_path, summary_lines, crit_json_text=None, crit_rc=0):
    """Fake guardrails-read.sh that answers --summary AND --severity distinctly —
    the wrapper now calls it twice, and the two payloads have different shapes."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    for real in (_WRAPPER, _WRAPPER.parent / "guardrail_manifest.py"):
        shutil.copy(real, tmp_path / real.name)
    (tmp_path / "_paths.sh").write_text("# stub\n")
    reader = tmp_path / "guardrails-read.sh"
    body = "#!/usr/bin/env bash\n"
    body += 'if [ "${1:-}" = "--severity" ]; then\n'
    if crit_json_text is not None:
        body += "  printf '%s\\n' {}\n".format(shlex.quote(crit_json_text))
    body += "  exit {}\nfi\n".format(crit_rc)
    for ln in summary_lines:
        body += "echo {}\n".format(shlex.quote(ln))
    body += "exit 0\n"
    reader.write_text(body)
    reader.chmod(0o755)
    return tmp_path / _WRAPPER.name


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
def test_wrapper_fetches_critical_tier_and_renders_it_in_full(tmp_path):
    script = _branching_reader_env(
        tmp_path,
        ["guard-001: [alpha] truncated summary text", "guard-002: [beta] b"],
        crit_json_text=json.dumps(
            [{"id": "guard-001", "category": "alpha", "rule": "THE FULL UNTRUNCATED RULE"}]
        ),
    )
    r = _run(script, tmp_path)
    assert r.returncode == 0, r.stderr
    assert "=== CRITICAL guardrails (1)" in r.stdout
    assert "THE FULL UNTRUNCATED RULE" in r.stdout
    assert "guard-001" in listed_ids(r.stdout), "id must also stay in the rollup"


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
def test_wrapper_degrades_to_plain_manifest_when_severity_fetch_fails(tmp_path):
    """Fail-open contract: the CRITICAL section is an enhancement. A reader that
    cannot answer --severity (older daemon, transient error) must cost us the
    section only — never the manifest (the g-115-6703 lesson, applied forward)."""
    script = _branching_reader_env(
        tmp_path, ["guard-001: [alpha] a", "guard-002: [beta] b"], crit_rc=1,
    )
    r = _run(script, tmp_path)
    assert r.returncode == 0, r.stderr
    assert listed_ids(r.stdout) == ["guard-001", "guard-002"]
    assert "=== CRITICAL" not in r.stdout
    assert "without the CRITICAL-full section" in r.stderr


# ── : --critical-only ──────────────────────────────────────────────
# A caller that needs the always-on rules and not the whole-corpus index (the
# post-compaction re-prime of an observer session) must pay a cost that does not
# grow with the corpus. The mode lives INSIDE this component, not in a copy of
# its steps (guard-2676). These pin: the payload is the core and nothing else;
# the default output is untouched by the flag's existence; an empty core is a
# REFUSAL here (it is the whole payload, and empty reads as "no CRITICAL rules");
# the coverage checks still run; and the budget is counted on what is emitted.

_CRIT_TWO = [
    {"id": "guard-002", "category": "beta", "rule": "FULL RULE TEXT TWO"},
    {"id": "guard-001", "category": "alpha", "rule": "FULL RULE TEXT ONE"},
]
_SRC_THREE = "guard-001: [alpha] a\nguard-002: [beta] b\nguard-003: [alpha] c\n"


def _crit_file(tmp_path, payload):
    path = tmp_path / "crit.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload))
    return str(path)


def test_critical_only_emits_the_core_and_not_the_id_manifest(monkeypatch, capsys, tmp_path):
    crit = _crit_file(tmp_path, _CRIT_TWO)
    rc, out, err = _run_main(
        monkeypatch, capsys, _SRC_THREE, argv=["--critical-json-file", crit, "--critical-only"],
    )
    assert rc == 0, err
    assert "=== CRITICAL guardrails (2)" in out
    assert out.index("FULL RULE TEXT ONE") < out.index("FULL RULE TEXT TWO")
    # None of the id rollup: no category line, no listed id, and no legend for
    # rows that are not there.
    assert "[alpha] (" not in out and listed_ids(out) == [] and gm.ID_LEGEND not in out
    # The reader is told the rest of the corpus exists and where to expand it.
    assert out.endswith(gm.CRITICAL_ONLY_FOOTER)
    assert "guardrails-read.sh --id" in gm.CRITICAL_ONLY_FOOTER


def test_default_output_is_byte_identical_without_the_flag(monkeypatch, capsys, tmp_path):
    """The mode must not move the output every other caller (prime, worker-loop)
    reads: with the flag absent the payload is still the CRITICAL core, then the
    legend, then the id manifest, assembled from the three public pieces."""
    crit = _crit_file(tmp_path, _CRIT_TWO)
    rc, out, err = _run_main(
        monkeypatch, capsys, _SRC_THREE, argv=["--critical-json-file", crit],
    )
    manifest_text = gm.build(io.StringIO(_SRC_THREE))[0]
    core_text = gm.render_critical(crit)[0]
    assert rc == 0 and out == core_text + gm.ID_LEGEND + manifest_text
    assert gm.CRITICAL_ONLY_FOOTER not in out


@pytest.mark.parametrize("payload", [None, "[]", "NOT JSON {{{"], ids=["no-file", "empty-list", "malformed"])
def test_critical_only_refuses_when_there_is_no_core_to_emit(monkeypatch, capsys, tmp_path, payload):
    """Both ways the core can be missing. The default path degrades to yesterday's
    manifest; here the core is the whole payload, so degrading would hand the
    caller an empty stdout that reads as a corpus with no CRITICAL rules."""
    argv = ["--critical-only"]
    if payload is not None:
        argv += ["--critical-json-file", _crit_file(tmp_path, payload)]
    rc, out, err = _run_main(monkeypatch, capsys, _SRC_THREE, argv=argv)
    assert rc == 2
    assert out == "", "a refusal must leave stdout empty, never a partial payload"
    assert "REFUSING --critical-only" in err


def test_critical_only_still_enforces_the_coverage_assertion(monkeypatch, capsys, tmp_path):
    """The id manifest is not emitted, but the corpus is still parsed and counted:
    the mode cannot hide a thin or mis-parsed corpus behind a healthy-looking core."""
    crit = _crit_file(tmp_path, _CRIT_TWO)
    rc, out, err = _run_main(
        monkeypatch, capsys, _SRC_THREE,
        argv=["--critical-json-file", crit, "--critical-only", "--assert-total", "99"],
    )
    assert rc == 2 and out == "" and "COVERAGE MISMATCH" in err


def test_critical_only_cost_does_not_grow_with_the_corpus(monkeypatch, capsys, tmp_path):
    """The reason the mode exists. A 20,000-id corpus breaches the budget in the
    default shape (pinned above); the same corpus under --critical-only emits the
    core alone, so it neither breaches nor grows."""
    crit = _crit_file(tmp_path, _CRIT_TWO)
    big = "\n".join("guard-{:05d}: [cat-{}] rule text".format(i, i % 5) for i in range(1, 20001))
    rc_full, out_full, err_full = _run_main(
        monkeypatch, capsys, big, argv=["--critical-json-file", crit],
    )
    rc_only, out_only, err_only = _run_main(
        monkeypatch, capsys, big, argv=["--critical-json-file", crit, "--critical-only"],
    )
    assert rc_full == 0 and "BUDGET BREACH" in err_full
    assert rc_only == 0 and "BUDGET BREACH" not in err_only
    assert len(out_only.encode("utf-8")) < 1_000 < len(out_full.encode("utf-8"))


def _run_with(script, tmp_path, *args):
    # Same call shape as _run (guard-580 / guard-581 / guard-955) plus argv.
    env = dict(os.environ, STORAGE_BACKEND="local")
    return subprocess.run(
        [BASH, pathlib.Path(script).as_posix(), *args], cwd=str(tmp_path), env=env,
        capture_output=True, text=True, timeout=60,
    )


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
def test_wrapper_passes_critical_only_through_and_emits_just_the_core(tmp_path):
    script = _branching_reader_env(
        tmp_path,
        ["guard-001: [alpha] truncated summary text", "guard-002: [beta] b"],
        crit_json_text=json.dumps(
            [{"id": "guard-001", "category": "alpha", "rule": "THE FULL UNTRUNCATED RULE"}]
        ),
    )
    r = _run_with(script, tmp_path, "--critical-only")
    assert r.returncode == 0, r.stderr
    assert "THE FULL UNTRUNCATED RULE" in r.stdout
    assert listed_ids(r.stdout) == [] and "[beta]" not in r.stdout, "the id rollup leaked in"


@pytest.mark.skipif(not _WRAPPER.exists(), reason="wrapper not present")
def test_wrapper_critical_only_refuses_when_the_severity_fetch_fails(tmp_path):
    script = _branching_reader_env(
        tmp_path, ["guard-001: [alpha] a", "guard-002: [beta] b"], crit_rc=1,
    )
    r = _run_with(script, tmp_path, "--critical-only")
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert r.stdout == "", "the default path's plain manifest must NOT stand in for the core"
    assert "REFUSING --critical-only" in r.stderr


# ── --session-delta (2026-12-01, the worker light prime's re-entry read) ──────
# Once per session the default payload, recording every id in the session ledger;
# each later call the CRITICAL core again plus only the rules added since, and a
# line naming how many were left out. Never fewer bytes than that, never silent.

def _seen_dir(monkeypatch, tmp_path):
    d = tmp_path / "seen"
    d.mkdir()
    monkeypatch.setenv("SESSION_SEEN_DIR", str(d))
    return d / "light-prime-seen-guardrails"


def test_session_delta_first_call_is_the_default_payload_and_records_every_id(monkeypatch, capsys, tmp_path):
    ledger = _seen_dir(monkeypatch, tmp_path)
    crit = _crit_file(tmp_path, _CRIT_TWO)
    rc, out, err = _run_main(monkeypatch, capsys, _SRC_THREE,
                             argv=["--critical-json-file", crit, "--session-delta"])
    assert rc == 0, err
    assert out == gm.render_critical(crit)[0] + gm.ID_LEGEND + gm.build(io.StringIO(_SRC_THREE))[0]
    lines = ledger.read_text().splitlines()
    assert lines[0].startswith("#first-shown ")
    assert sorted(lines[1:]) == ["guard-001", "guard-002", "guard-003"]


def test_session_delta_later_call_prints_the_core_and_only_the_new_rules(monkeypatch, capsys, tmp_path):
    ledger = _seen_dir(monkeypatch, tmp_path)
    crit = _crit_file(tmp_path, _CRIT_TWO)
    argv = ["--critical-json-file", crit, "--session-delta"]
    _run_main(monkeypatch, capsys, _SRC_THREE, argv=argv)
    grown = _SRC_THREE + "guard-004: [gamma] d\n"
    rc, out, err = _run_main(monkeypatch, capsys, grown, argv=argv)
    assert rc == 0, err
    # The CRITICAL core comes back in full: a compaction may have removed it.
    assert out.startswith(gm.render_critical(crit)[0])
    assert "FULL RULE TEXT ONE" in out and "FULL RULE TEXT TWO" in out
    # Only the new rule is listed, and the reader is told how many were left out.
    assert listed_ids(out) == ["guard-004"]
    assert "The other 3 active rules" in out and "guardrail-manifest.sh" in out
    assert gm.ID_LEGEND not in out
    assert "guard-004" in ledger.read_text().split()


def test_session_delta_with_nothing_new_names_what_it_left_out(monkeypatch, capsys, tmp_path):
    _seen_dir(monkeypatch, tmp_path)
    crit = _crit_file(tmp_path, _CRIT_TWO)
    argv = ["--critical-json-file", crit, "--session-delta"]
    _run_main(monkeypatch, capsys, _SRC_THREE, argv=argv)
    rc, out, err = _run_main(monkeypatch, capsys, _SRC_THREE, argv=argv)
    assert rc == 0, err
    assert listed_ids(out) == []
    assert "No guardrail was added" in out and "its 3 active rules are not repeated" in out
    assert out.startswith(gm.render_critical(crit)[0])


def test_session_delta_with_no_session_to_key_on_prints_the_default_payload(monkeypatch, capsys, tmp_path):
    for var in ("SESSION_SEEN_DIR", "MIND_AGENT", "MIND_SID"):
        monkeypatch.delenv(var, raising=False)
    crit = _crit_file(tmp_path, _CRIT_TWO)
    rc, out, err = _run_main(monkeypatch, capsys, _SRC_THREE,
                             argv=["--critical-json-file", crit, "--session-delta"])
    assert rc == 0
    assert out == gm.render_critical(crit)[0] + gm.ID_LEGEND + gm.build(io.StringIO(_SRC_THREE))[0]
    assert "no session folder to key on" in err


def test_session_delta_coverage_checks_still_refuse_before_any_ledger_write(monkeypatch, capsys, tmp_path):
    ledger = _seen_dir(monkeypatch, tmp_path)
    rc, out, err = _run_main(monkeypatch, capsys, _SRC_THREE,
                             argv=["--session-delta", "--assert-total", "99"])
    assert rc == 2 and out == "" and "COVERAGE MISMATCH" in err
    assert not ledger.exists()


def test_session_delta_and_critical_only_are_exclusive(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _run_main(monkeypatch, capsys, _SRC_THREE, argv=["--session-delta", "--critical-only"])
    assert exc.value.code == 2
