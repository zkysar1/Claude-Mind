"""Regression guard for the escalation-aspiration wiring ().

Framework canaries must resolve their escalation aspiration per deployment via
`_escalation_target.resolve()` + `source_flag()` instead of hardcoding a literal.
`asp-115` is the UPSTREAM deployment's recurring-infrastructure queue and exists
in no other deployment, so a literal there files nothing downstream — and these
callers log the add-goal failure as data rather than raising, so the escalation
failure never escalates.

THE TWO-HALF SHAPE THIS FILE PINS
---------------------------------
A naive "zero occurrences of the literal" test is WRONG HERE, and would have
reported the fix as a regression. The sanctioned pattern ends in a fail-open
FALLBACK ARM that deliberately re-introduces the literal:

    except Exception:
        ESCALATION_ASP, _VIA, ESCALATION_SOURCE = "asp-115", "fallback:...", "world"

so that a broken resolver is never WORSE than the literal it replaced. Wiring 13
sites therefore ADDED ~13 literal occurrences: a raw grep went 25 -> 27 while the
actual defect went 25 -> 1. Hence two tests that pull in opposite directions:

  * test_no_literal_asp_id_as_primary_value  — the defect must stay at zero
  * test_sanctioned_fallback_arms_survive    — the fallbacks must NOT be deleted

The second exists because the cheapest way to make the first "pass harder" is to
strip the fail-open arms, which would convert a loud degradation into a crash on
the iteration-close path. Neither test is meaningful without the other.

Hermetic: pure filesystem scan + tmp-dir fixtures. No daemon, no credentials.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from _escalation_target import agent_home, resolve, source_flag  # noqa: E402

# parents: [0]=tests [1]=scripts [2]=core [3]=REPO. parents[2] here made every
# scan walk `<repo>/core/core/scripts`, which does not exist — so the offender
# scan found zero files and PASSED VACUOUSLY. Caught on the first run only by
# test_scan_corpus_is_non_vacuous + test_sanctioned_fallback_arms_survive below;
# a single-direction "assert no offenders" test would have shipped green forever
# against an empty corpus (rb-245 class, in this file's own harness).
REPO = Path(__file__).resolve().parents[3]
SCAN_ROOTS = ("core/scripts", "mind_api/src")

# Floor for the scanned-file count. Its only job is to fail loudly if the scan
# root ever breaks again; well below the real corpus so normal churn never trips it.
MIN_SCANNED_FILES = 200

# A literal aspiration id is a DEFECT only when it is the primary value in a
# goal-filing path. These three classes are legitimate and must not be counted.
FALLBACK_ARM = re.compile(
    r'fallback|except|\|\|\s*_|\bor\s+"asp-|environ\.get|_out=|CACHE\s*=|DEFAULT_CANDIDATES')
DOC_OR_HELP = re.compile(r'help\s*=|usage|e\.g\.|default:|>&2|print\(|"""')
FILING_PATH = re.compile(
    r'add[-_]goal|aspirations_add_goal|TARGET_ASP|ASP_ID\s*=|target_asp\s*=|'
    r'aspiration_id.*=|ASPIRATION=')

# Sites NOT routed through the local resolver, each with its reason. Two kinds:
# WRONG-FIX (the local resolver is the wrong tool) and QUARANTINED (a real
# defect, owned by a named open goal). Quarantine entries are deletions-in-
# waiting: when the owning goal lands, remove the entry and the predicate
# tightens on its own. Mirrors run-invisible-suites.sh's known-red quarantine.
#
# The predicate is deliberately asp-NNN-wide, not asp-115-only.  was
# scoped to the literal asp-115 and closed it (25 -> 1); this scan then proved
# that scope too narrow — the defect is hardcoding a deployment-specific
# aspiration id in a write path, and the same bug wears other numbers.
ALLOWLIST = {
    # DOC. This script IS the add-goal CLI; the literal is a usage example
    # inside its own --help heredoc, not a filing call.
    "core/scripts/aspirations-add-goal.sh": "doc: usage example in the --help heredoc",
    # MINTED. The seed goal goes under the aspiration this script created one call earlier
    # through aspirations-add.sh, whose queue is the world. A resolved source could name an
    # agent queue that happens to hold the same id; test_followup_capture.py pins the pair.
    "core/scripts/followup-capture.py": "the id was minted in the world queue by this script",
    # The four QUARANTINE entries that stood here (stall-goal-filer,
    # insight-trigger-gate, inactivity-detector, cargo-cult-detector) were
    # deleted 2026-09-07 when  wired all four through the resolver.
    # The WRONG-FIX entry for cross-world-inject-goal.sh went with 
    # site 5: its default now resolves in the TARGET world through
    # `escalation-target.sh --world-dir` (never this deployment's queue), so the
    # predicate guards that file too. Deleting entries is the point: the
    # predicate tightens on its own, so this ALLOWLIST now holds only the two
    # sites that must NEVER be wired.
}


def _iter_source_lines():
    """(relpath, lineno, line) for every executable line in the scan roots."""
    for root in SCAN_ROOTS:
        for path in sorted((REPO / root).rglob("*")):
            if path.suffix not in (".py", ".sh"):
                continue
            if "tests" in path.parts or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(REPO).as_posix()
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            in_docstring = False
            for i, line in enumerate(lines, 1):
                if path.suffix == ".py":
                    if line.count('"""') % 2 == 1:
                        in_docstring = not in_docstring
                        continue
                    if in_docstring:
                        continue
                stripped = line.strip()
                if stripped.startswith("#") or stripped.startswith("//"):
                    continue
                yield rel, i, line


def test_scan_corpus_is_non_vacuous():
    """Every scan test below is an ASSERT-NO-OFFENDERS, which an empty corpus
    satisfies trivially. Pin the corpus so a broken SCAN_ROOTS/REPO can never
    masquerade as a clean result (verify-before-assuming rule 5)."""
    for root in SCAN_ROOTS:
        assert (REPO / root).is_dir(), "scan root missing: %s" % (REPO / root)
    seen = {rel for rel, _, _ in _iter_source_lines()}
    assert len(seen) >= MIN_SCANNED_FILES, (
        "scan covered only %d files (floor %d) — the scan root is probably "
        "wrong, and every assert-no-offenders test here is passing vacuously."
        % (len(seen), MIN_SCANNED_FILES))


def test_no_literal_asp_id_as_primary_value():
    """No literal asp-NNN as the primary value in a goal-filing path."""
    offenders = []
    for rel, lineno, line in _iter_source_lines():
        if not re.search(r'"asp-\d{3}"|\basp-\d{3}\b', line):
            continue
        if FALLBACK_ARM.search(line) or DOC_OR_HELP.search(line):
            continue
        if not FILING_PATH.search(line):
            continue
        if rel in ALLOWLIST:
            continue
        offenders.append("%s:%d  %s" % (rel, lineno, line.strip()[:110]))

    assert not offenders, (
        "Literal aspiration id used as a primary value in a filing path.\n"
        "Route through _escalation_target.resolve()+source_flag() (python) or\n"
        "core/scripts/escalation-target.sh (shell). If the local resolver is\n"
        "genuinely the wrong tool (e.g. the id names a REMOTE world), add the\n"
        "file to ALLOWLIST above WITH the reason.\n  " + "\n  ".join(offenders))


def test_the_fresh_eyes_reviews_file_where_this_world_files():
    """The same defect in a skill text: `aspirations-add-goal.sh asp-115` answers
    aspiration_not_found in every world but the upstream one."""
    literal = re.compile(r"aspirations-add-goal\.sh[^`\n]*\basp-\d{3}\b")
    assert literal.search("`bash core/scripts/aspirations-add-goal.sh asp-115` with stdin")
    for skill in ("fresh-eyes-review", "fresh-eyes-program"):
        text = (REPO / ".claude" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
        assert not literal.search(text), skill
        assert "escalation-target.sh" in text, skill


def test_escalation_target_imports_are_fail_open():
    """Every import of _escalation_target must be inside a guarded try/except.

    Counterweight to the test above: the cheapest way to shrink a raw 'asp-115'
    grep is to delete the fail-open arms, which turns a loud degradation into an
    ImportError on the iteration-close path.

    This asserts the PROPERTY (each import site is guarded) rather than counting
    duplicate copies of the boilerplate. The count form is what a first draft of
    this file used, and it was wrong in a way that mattered: it pinned 13 copies
    of a try/except, so consolidating them into one shared helper — a legitimate
    and arguably better design — would have FAILED the guard while improving the
    code. A test that punishes the correct refactor teaches people to delete the
    test. (fresh-eyes F-2, g-115-4166.)
    """
    import ast

    unguarded = []
    for root in SCAN_ROOTS:
        for path in sorted((REPO / root).rglob("*.py")):
            if "tests" in path.parts or "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            rel = path.relative_to(REPO).as_posix()

            guarded = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Try):
                    for child in ast.walk(node):
                        if isinstance(child, ast.ImportFrom) and \
                                child.module == "_escalation_target":
                            guarded.add(child.lineno)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and \
                        node.module == "_escalation_target" and \
                        node.lineno not in guarded:
                    unguarded.append("%s:%d" % (rel, node.lineno))

    assert not unguarded, (
        "_escalation_target imported OUTSIDE a try/except — a resolver failure "
        "becomes an ImportError on the iteration-close path instead of a "
        "fail-open degradation to the upstream default:\n  "
        + "\n  ".join(unguarded))


def test_no_hardcoded_world_source_in_escalation_filing():
    """Filing calls must pass a resolved source, not a pinned 'world'.

    A resolved id filed with the wrong --source reproduces the original bug in
    a new costume: the id resolves, the store does not hold it, and the add
    fails aspiration_not_found again (see _escalation_target.source_flag).
    """
    offenders = []
    for rel, lineno, line in _iter_source_lines():
        if rel in ALLOWLIST or "_rt.py" in rel:
            continue  # _rt.py is the generic client; "world" is its API default
        hardcoded = ('source="world"' in line) or ('"--source", "world"' in line)
        if hardcoded and re.search(r"add[-_]goal|aspirations_add_goal", line):
            offenders.append("%s:%d  %s" % (rel, lineno, line.strip()[:110]))
    assert not offenders, (
        "Goal-filing call pins source='world' instead of source_flag().\n  "
        + "\n  ".join(offenders))


# --- Behavioural proof: the resolver actually diverges --------------------

def _write_queue(path, asp_ids, titles=None, statuses=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    titles = titles or {}
    statuses = statuses or {}
    path.write_text(
        "".join('{"id": "%s", "title": "%s", "status": "%s", "goals": []}\n'
                % (a, titles.get(a, "t"), statuses.get(a, "active"))
                for a in asp_ids),
        encoding="utf-8")


def _write_routing(world, asp_id, source="world"):
    """A deployment-routing.md in the documented two-table shape: this world's
    own row first, then the sibling-deployments table that must NOT be read."""
    conv = world / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "deployment-routing.md").write_text(
        "# Deployment Routing\n\n## This world\n\n"
        "| Purpose | Target | `--source` |\n|---|---|---|\n"
        "| Framework-hygiene / maintenance catch-all | **%s** | `%s` |\n\n"
        "## Known sibling mappings\n\n"
        "| Deployment | Catch-all | `--source` | Note |\n|---|---|---|---|\n"
        "| Other-Mind | agent `asp-777` \"Maintain Agent Health\" | `agent` | n/a |\n"
        % (asp_id, source),
        encoding="utf-8")


def test_resolver_picks_asp_115_when_present(tmp_path):
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-115", "asp-007"])
    _write_queue(agent / "aspirations.jsonl", ["asp-001"])
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-115"
    assert via == "resolved:exists-in-queue"
    assert source_flag(asp, world, agent) == "world"


def test_resolver_falls_through_to_agent_queue_when_asp_115_absent(tmp_path):
    """The whole point: a deployment without asp-115 must NOT file into it."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-007"])
    _write_queue(agent / "aspirations.jsonl", ["asp-001"])
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-001", "must not fall back to the absent upstream literal"
    assert via == "resolved:exists-in-queue"
    # And the source must follow the id into the AGENT store, or the add fails
    # aspiration_not_found exactly as it did before the fix.
    assert source_flag(asp, world, agent) == "agent"


def test_resolver_returns_loud_default_when_nothing_exists(tmp_path):
    """Nothing resolvable -> keep the upstream default so the add fails LOUDLY."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-999"])
    _write_queue(agent / "aspirations.jsonl", ["asp-998"])
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-115"
    assert via == "fallback:none-exist"


# --- 2026-08-30: the third deployment (coach@zc-03) ------------------------
#
# Neither candidate existed there, no convention file, so every watchdog
# escalation failed aspiration_not_found on every tick — 28 GitDriftProbe posts
# in 5 h and never a goal. Three doors close it: the deployment-routing.md the
# skills already route through, a liveness filter on candidates (the upstream
# world's RETIRED asp-001 must never be targeted), and a title heuristic for a
# world that carries neither.

def test_resolver_reads_this_worlds_deployment_routing_convention(tmp_path):
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-042", "asp-007"])
    _write_queue(agent / "aspirations.jsonl", ["asp-001"])
    _write_routing(world, "asp-042")
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-042", "the convention names this world's catch-all"
    assert via == "resolved:deployment-routing.md"
    assert source_flag(asp, world, agent) == "world"


def test_convention_outranks_the_candidate_list_but_not_the_config_override(tmp_path):
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-115", "asp-042"])
    _write_routing(world, "asp-042")
    assert resolve(tmp_path / "core", world, agent)[0] == "asp-042"
    core = tmp_path / "core"
    (core / "config").mkdir(parents=True)
    (core / "config" / "aspirations.yaml").write_text(
        "stale_cadence:\n  escalation_aspiration: asp-115\n", encoding="utf-8")
    asp, via = resolve(core, world, agent)
    assert asp == "asp-115" and via.startswith("config:")


def test_convention_naming_a_dead_or_absent_id_falls_through(tmp_path):
    """A stale convention must not reintroduce the bug through a new door."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-042", "asp-007"],
                 statuses={"asp-042": "retired"})
    _write_queue(agent / "aspirations.jsonl", ["asp-001"])
    _write_routing(world, "asp-042")
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-001" and via == "resolved:exists-in-queue"
    _write_routing(world, "asp-555")  # absent entirely
    assert resolve(tmp_path / "core", world, agent)[0] == "asp-001"


def test_sibling_deployment_rows_are_never_read_as_this_worlds_mapping(tmp_path):
    """The convention's second table lists OTHER deployments' catch-alls."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-777", "asp-042"])
    conv = world / "conventions"
    conv.mkdir(parents=True)
    (conv / "deployment-routing.md").write_text(
        "| Deployment | Catch-all | `--source` | Note |\n|---|---|---|---|\n"
        "| Other-Mind | agent `asp-777` | `agent` | n/a |\n", encoding="utf-8")
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp != "asp-777"


def test_retired_candidate_is_not_a_filing_target(tmp_path):
    """The upstream world carries a RETIRED asp-001 (archived: true). A record
    in that state is as absent as a missing id — targeting it lands a goal in a
    queue nothing selects from."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-001", "asp-007"],
                 statuses={"asp-001": "retired"})
    _write_queue(agent / "aspirations.jsonl", ["asp-002"],
                 titles={"asp-002": "Maintain Agent Health"})
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-002", "must skip the retired candidate"
    assert via.startswith("resolved:title-heuristic")
    assert source_flag(asp, world, agent) == "agent"


def test_title_heuristic_finds_the_operating_rhythm_home(tmp_path):
    """The coach@zc-03 queue, verbatim shape: no candidate, no convention."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-006", "asp-002", "asp-003", "asp-007"],
                 titles={"asp-002": "Operating Rhythm",
                         "asp-003": "Memory Hygiene: retirement, dedup, and a live usefulness signal",
                         "asp-006": "Yahoo Fantasy Sports API: OAuth, client, resource scripts",
                         "asp-007": "Coaching intelligence: long-horizon decision skills"})
    asp, via = resolve(tmp_path / "core", world, agent)
    assert asp == "asp-002", "Operating Rhythm outranks the hygiene aspiration"
    assert via.startswith("resolved:title-heuristic")
    assert source_flag(asp, world, agent) == "world"


def test_title_heuristic_prefers_world_over_agent_and_ignores_domain_titles(tmp_path):
    world, agent = tmp_path / "world", tmp_path / "agent"
    _write_queue(world / "aspirations.jsonl", ["asp-009"],
                 titles={"asp-009": "Ship the widget-service maintenance UI"})
    _write_queue(agent / "aspirations.jsonl", ["asp-004"],
                 titles={"asp-004": "Operating Rhythm"})
    asp, via = resolve(tmp_path / "core", world, agent)
    # "maintenance" is the weakest pattern; the specific one wins across queues
    # only within a queue — world is consulted first, and its only match is the
    # generic word, so it resolves there. This pins the documented order.
    assert asp == "asp-009"
    _write_queue(world / "aspirations.jsonl", ["asp-009"],
                 titles={"asp-009": "Ship the widget-service UI"})
    assert resolve(tmp_path / "core", world, agent)[0] == "asp-004"


# --- One agent's own maintenance home (agent_home) ------------------------

def test_agent_home_is_the_seeded_aspiration_and_never_a_shared_one(tmp_path):
    _write_queue(tmp_path / "aspirations.jsonl", ["asp-001", "asp-115"])
    assert agent_home(tmp_path) == "asp-001"


def test_agent_home_follows_an_agent_that_retired_the_seed(tmp_path):
    _write_queue(tmp_path / "aspirations.jsonl", ["asp-001", "asp-004", "asp-006"],
                 titles={"asp-004": "Ship the widget", "asp-006": "Maintain Agent Health"},
                 statuses={"asp-001": "retired"})
    assert agent_home(tmp_path) == "asp-006"


def test_agent_home_without_a_home_stays_the_seed_so_the_add_fails_loudly(tmp_path):
    _write_queue(tmp_path / "aspirations.jsonl", ["asp-004"], titles={"asp-004": "Ship the widget"})
    for where in (tmp_path, tmp_path / "missing", None):
        assert agent_home(where) == "asp-001", where


# --- Shell wrapper contract ----------------------------------------------

def test_shell_wrapper_emits_parseable_pair():
    """escalation-target.sh must emit '<asp-id> <source>' on one line.

    Five shell callers parse it with ${_et%% *} / ${_et##* }, so the two-field
    single-line shape IS the contract.
    """
    from _runtime_bash import bash_cmd  # rb-1472: never a bare "bash" argv[0]
    script = (REPO / "core" / "scripts" / "escalation-target.sh").as_posix()
    proc = subprocess.run(bash_cmd(script), capture_output=True, text=True,
                          timeout=60, cwd=str(REPO))
    assert proc.returncode == 0, proc.stderr
    parts = proc.stdout.strip().split()
    assert len(parts) == 2, "expected '<asp-id> <source>', got %r" % proc.stdout
    assert re.fullmatch(r"asp-\d{3}", parts[0]), parts[0]
    assert parts[1] in ("world", "agent"), parts[1]


# --- TARGET MODE: escalation-target.sh --world-dir ( site 5) -----
# Resolves against ANOTHER world's own data, fail-closed. These run the real
# wrapper as a subprocess: the property is the exit code and the stdout/stderr
# split, which an in-process call cannot see.

def _run_wrapper(*args, script=None):
    from _runtime_bash import bash_cmd  # rb-1472: never a bare "bash" argv[0]
    script = script or (REPO / "core" / "scripts" / "escalation-target.sh").as_posix()
    return subprocess.run(bash_cmd(script, *args), capture_output=True, text=True,
                          timeout=60, cwd=str(REPO))


def test_world_dir_mode_resolves_from_the_given_worlds_data_only(tmp_path):
    """Flip the source and the answer moves (rb-1737): the id comes from the named
    world, so two worlds give two different answers from one unchanged script."""
    a, b = tmp_path / "a", tmp_path / "b"
    _write_queue(a / "aspirations.jsonl", ["asp-050", "asp-777"],
                 titles={"asp-050": "Operating Rhythm", "asp-777": "Domain work"})
    _write_queue(b / "aspirations.jsonl", ["asp-115", "asp-007"])
    _write_routing(b, "asp-007")  # outranks asp-115, which is also live in b
    ra = _run_wrapper("--world-dir", str(a), "--asp")
    rb = _run_wrapper("--world-dir", str(b), "--asp")
    assert (ra.returncode, ra.stdout.strip()) == (0, "asp-050"), ra.stderr
    assert (rb.returncode, rb.stdout.strip()) == (0, "asp-007"), rb.stderr

    pair = _run_wrapper("--world-dir", str(a))
    assert pair.stdout.split() == ["asp-050", "world"], pair.stdout
    js = json.loads(_run_wrapper("--world-dir", str(a), "--json").stdout)
    assert js["aspiration"] == "asp-050"
    assert js["resolved_via"].startswith("resolved:title-heuristic"), js


def test_world_dir_mode_is_fail_closed_and_its_failures_are_distinguishable(tmp_path):
    """Nothing resolvable is an EXIT CODE, never the upstream default: the legacy
    mode's fail-open is exactly the bug here, a local id written into a remote
    world. And 'looked and found nothing' (4) is not 'could not look' (2), which
    must not share an outcome (guard-2586)."""
    only_retired = tmp_path / "only-retired"
    _write_queue(only_retired / "aspirations.jsonl", ["asp-115"],
                 statuses={"asp-115": "retired"})
    r = _run_wrapper("--world-dir", str(only_retired), "--asp")
    assert r.returncode == 4, (r.returncode, r.stdout, r.stderr)
    assert r.stdout.strip() == "", "a default leaked to stdout: %r" % r.stdout
    assert "no live aspiration" in r.stderr and str(only_retired) in r.stderr

    r = _run_wrapper("--world-dir", str(tmp_path / "missing"), "--asp")
    assert r.returncode == 2 and r.stdout.strip() == "", (r.returncode, r.stdout)
    assert "not a directory" in r.stderr

    r = _run_wrapper("--world-dir")
    assert r.returncode == 2 and "usage" in r.stderr, (r.returncode, r.stderr)


def test_world_dir_mode_fails_closed_when_the_resolver_cannot_run(tmp_path):
    """rc 5, on a wrapper copy with no resolver module beside it. Legacy mode
    degrades to the upstream default there (its documented posture); target mode
    must NOT, because a default is a local id. The legacy run is the positive
    control that the copy really is broken."""
    import shutil
    lone = tmp_path / "lone"
    lone.mkdir()
    shutil.copy(REPO / "core" / "scripts" / "escalation-target.sh",
                lone / "escalation-target.sh")
    world = tmp_path / "w"
    _write_queue(world / "aspirations.jsonl", ["asp-050"])
    script = (lone / "escalation-target.sh").as_posix()

    legacy = _run_wrapper(script=script)
    assert (legacy.returncode, legacy.stdout.strip()) == (0, "asp-115 world"), (
        "control failed: the copy is not broken, so the next assertion proves nothing: "
        "%r %r" % (legacy.stdout, legacy.stderr))

    r = _run_wrapper("--world-dir", str(world), "--asp", script=script)
    assert r.returncode == 5, (r.returncode, r.stdout, r.stderr)
    assert r.stdout.strip() == "", "a default leaked to stdout: %r" % r.stdout
    assert "could not run the resolver" in r.stderr


def test_a_core_root_override_never_reaches_a_peer_world(tmp_path):
    """core_root=None is what target mode passes. The operator override is a
    statement about THIS deployment: with a core root it wins (the control), and
    without one it cannot be consulted."""
    core = tmp_path / "core"
    (core / "config").mkdir(parents=True)
    (core / "config" / "aspirations.yaml").write_text(
        "stale_cadence:\n  escalation_aspiration: asp-777\n", encoding="utf-8")
    peer = tmp_path / "peer"
    _write_queue(peer / "aspirations.jsonl", ["asp-050"],
                 titles={"asp-050": "Operating Rhythm"})
    asp, via = resolve(core, peer, None)
    assert asp == "asp-777" and via.startswith("config:"), (
        "control failed: the override must apply when a core root IS given: %r" % ((asp, via),))
    asp, via = resolve(None, peer, None)
    assert asp == "asp-050" and via.startswith("resolved:title-heuristic"), (asp, via)
