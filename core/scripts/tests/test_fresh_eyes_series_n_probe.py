""" — the Phase 2.0(a) series-index probe lives in a script and reads a row's OWN index.

WHY THIS FILE EXISTS. The probe that allocates the next series index N used to be one
line of `.claude/skills/fresh-eyes-review/SKILL.md`. A skill body is rewritten with its
invocation arguments before the model reads it, so under `--cadence` (the only automatic
path) the awk positional parameter in that line became `match(--cadence, ...)` — valid
awk, exit 0, no output. Branch 3 (the table-row branch) silently vanished and a shard whose
index lives only in table rows read 34 against a true 202, so the next pass would have
minted a slot that already holds a reading (guard-5508). The probe now lives in
`core/scripts/fresh-eyes-series-n.sh`, which is never rewritten.

THE SECOND DEFECT, FIXED IN THE SAME MOVE. Branch 3 used to take the FIRST `N=` in a
`|` row as that row's index. A row's first `N=` is often somebody else's: a cell reading
"carried from N=182" ahead of its own `**N=183` returned 182 (a COLLISION, the dangerous
direction), and a value row reading "carry it to N=196" returned 196 (a skipped index).
Both were held off only by a write-side convention (guard-5784). The script reads each
row's OWN index instead: the bold `N=k` that OPENS a cell, leftmost in the row. Measured on
the five live shards the new rule returned the same N as the old one on every shard (204,
200, 190, 139, 202) and corrected the two zeta rows whose first `N=` was a backward pointer.

WHAT IS PINNED, AND WHAT KILLS IT (mutation matrix in the design notes of g-115-10980):
  * no positional parameter anywhere in the SKILL.md          -> re-inlining the awk line
  * the SKILL.md calls the script, once                       -> deleting the call
  * a value row's forward pointer is not a series point       -> reverting to first-`N=`
  * a backward pointer ahead of the own index is not the row  -> reverting to first-`N=`
  * only a cell-HEAD bold token counts                        -> dropping the cell anchor
  * the row's FIRST cell-head bold token is its index         -> `grep -o` (every token)
  * a capital-N word ahead of the index cannot drop the row   -> a `[^N]*` prefix (g-115-10215)
  * "handoff to N=k" headings are excluded in any casing      -> dropping `-i`
  * a missing / empty authoritative read is fatal, rc 1       -> removing either guard
  * --prior: line 1 is the bare N, then the prior point from  -> a second store read, or a
    the SAME read (one backend call); an unreadable read prints  prior line on a failed read
    nothing; a block it cannot place says UNLOCATED (item 395)

The seam: `FRESH_EYES_SERIES_N_SCRIPT` / `FRESH_EYES_SKILL_MD` point the suite at a mutated
copy. Unset (production), both resolve to the repo's own files.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

REPO = Path(__file__).resolve().parents[3]
SCRIPT = Path(os.environ.get("FRESH_EYES_SERIES_N_SCRIPT") or REPO / "core" / "scripts" / "fresh-eyes-series-n.sh")
SKILL = Path(os.environ.get("FRESH_EYES_SKILL_MD") or REPO / ".claude" / "skills" / "fresh-eyes-review" / "SKILL.md")
SHARD_DIR = "knowledge/tree/system/directive-lane-compliance"
CALL_LINE = "Bash: bash core/scripts/fresh-eyes-series-n.sh --prior"

# --- the harness's own substitution, as guard-5508 measured it ----------------------------
_POSITIONAL = re.compile(r"\$(\d+)(?!\w)")
# --- the wider net OUTCOME 3 names: any $digit, $@, $* ------------------------------------
_POSITIONAL_ANY = re.compile(r"\$\d|\$@|\$\*")


def _inject(text: str, args: list[str]) -> str:
    """What `/fresh-eyes-review --cadence` delivers: every `$N` replaced by argument N."""
    return _POSITIONAL.sub(lambda m: args[int(m.group(1))] if int(m.group(1)) < len(args) else "", text)


def _run(tmp_path: Path, shard: str | None, *, agent: str | None = "alpha", args: tuple[str, ...] = ()):
    """Run the REAL script against a temp world on the local backend (the file IS the store)."""
    world = tmp_path / "world"
    shard_dir = world / SHARD_DIR
    shard_dir.mkdir(parents=True, exist_ok=True)
    # Another agent's shard: this world keeps the series, whoever's shard is missing.
    (shard_dir / "directive-lane-series-bravo.md").write_text("### Reading (N=7)\n", encoding="utf-8")
    if shard is not None:
        (shard_dir / "directive-lane-series-alpha.md").write_bytes(shard.encode("utf-8"))
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "STORAGE_S3_ENDPOINT_URL")}
    env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(world)})
    if agent is not None:
        env["MIND_AGENT"] = agent
    # BASH, never a bare "bash" argv[0] (guard-580); .as_posix(), never str(Path) (guard-581).
    return subprocess.run([BASH, SCRIPT.as_posix(), *args], cwd=str(REPO), capture_output=True, text=True, env=env)


def _skill_lines() -> list[str]:
    return SKILL.read_text(encoding="utf-8").split("\n")


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


# ─── SKILL.md: nothing the harness can rewrite ──────────────────────────────────────────

def test_skill_md_carries_no_positional_parameter():
    """Any `$N`, `$@` or `$*` in a skill body is at the mercy of the invocation arguments.
    Prose counts too: say "positional parameter", never the literal token."""
    hits = [(i + 1, m.group(0)) for i, l in enumerate(_skill_lines()) for m in _POSITIONAL_ANY.finditer(l)]
    assert not hits, f"positional parameter(s) in {SKILL.name}: {hits}"


def test_the_scan_can_fire_positive_control():
    """A scan that cannot fire proves nothing (guard-1760): the pre-fix awk line is a hit."""
    old = "awk 'match($0, /N=[0-9]+/) { print substr($0, RSTART, RLENGTH) }'"
    assert _POSITIONAL_ANY.search(old)
    assert "match(--cadence," in _inject(old, ["--cadence"])


def test_injection_under_cadence_is_the_identity_on_the_whole_skill():
    """The invariant itself: what the model reads under `--cadence` is what is on disk."""
    text = SKILL.read_text(encoding="utf-8")
    assert _inject(text, ["--cadence"]) == text


def test_the_skill_calls_the_probe_script_exactly_once():
    calls = [l for l in _skill_lines() if not _is_comment(l) and l.strip() == CALL_LINE]
    assert len(calls) == 1, f"expected one `{CALL_LINE}` line, found {len(calls)}"


def test_the_re_run_comes_before_the_row_is_written():
    """N is allocated at WRITE time () and the row is written at Phase 5.6. A re-run ordered
    "before the Phase 8 write" comes after the row and can no longer move its number."""
    text = " ".join(l.strip().lstrip("#").strip() for l in _skill_lines())
    at = text.index("Re-run it as the last step before")
    order = text[at:text.index("and use THAT max+1", at)]
    assert "Phase 5.6" in order and "Phase 8" not in order, order


def test_the_probe_is_not_inlined_back_into_the_skill():
    """The awk construct is what the harness corrupted; it belongs in the script only."""
    inline = [i + 1 for i, l in enumerate(_skill_lines()) if not _is_comment(l) and "match(" in l]
    assert not inline, f"inline awk match() in {SKILL.name} at lines {inline}"


# ─── the script: what it returns ────────────────────────────────────────────────────────

# A field|value shape (the index lives in headings and in a bold first cell). The value rows
# carry a FORWARD pointer, a stray large token, and a closing bold marker before an unbolded
# reference — none of them is a series point. Expected N: 202.
VALUE_ROWS = """\
# Series
### Reading at 2026-10-01 (agent, N=201, since 100)
| field | value |
|---|---|
| **N=201** | the 201st reading |
| cadence | series since 100 (the N=200 row) |
### Reading at 2026-10-02 (agent, N=202, since 140)
| field | value |
|---|---|
| **N=202** | the 202nd reading |
| carry | N=203 will re-score this window |
| note | **Population note:** N=250's figures differ |
### Handoff to N=203
"""

# A horizontal shape where the index sits in a LATER cell. Row N=183 opens with a backward
# pointer; row N=184 opens with two and carries a second bold index after its own. Expected: 184.
# Rows N=116, N=135 and N=164 are the  fixtures; N=183 and N=184 are modelled on the
# zeta pointer rows that  measured.
TABLE_ROWS = """\
# Series
| when | share | verdict |
|---|---|---|
| 2026-08-29 | **15.7%** (NEW lane) | **N=116 — NEW lane** |
| 2026-09-04 | **~15%** (UNCHANGED from last week) | **N=135 — held** |
| 2026-09-17 | **28.3%** (NOT comparable) | ** N=164 — spaced older style** |
| 2026-09-26 | carried from N=182 (diff 25) | **N=183 — POINTER ROW; a later cell names N=190** |
| 2026-09-27 | prior points N=181, N=182 | **N=184 — next** | **N=185 — predicted** |
"""

# The newest row has a capital-N word ahead of its own index. A `[^N]*` prefix drops it and
# the probe returns the row before it (). Expected: 164.
CAPITAL_N_NEWEST = """\
# Series
| when | share | verdict |
|---|---|---|
| 2026-09-16 | **28.0%** (steady) | **N=163 — steady** |
| 2026-09-17 | **28.3%** (NOT comparable) | **N=164 — NOT comparable to N=163** |
"""

# The live echo shard has no N= heading and opens every row with a bold N= (measured under ).
ECHO_SHAPE = """\
# Series
| point | share | verdict |
|---|---|---|
| **N=188** 2026-10-02 08:30 | 30% | a row |
| **N=189** 2026-10-03 02:10 | 31% | another row that names N=191 in its body |
| **N=190** 2026-10-03 08:30 | 32% | newest |
"""

HEADINGS_ONLY = """\
## N=137 — 2026-09-30
body text that cites nothing
## Notes without an index
## N=139 — 2026-10-02T17:2x
### Handoff to N=140
"""

CAPS_HANDOFF = """\
## N=55 — reading
## N=56 — reading
### HANDOFF to N=57
"""


@pytest.mark.parametrize(
    "shard, expected",
    [
        pytest.param(VALUE_ROWS, "202", id="value-row-forward-pointer-and-closing-bold-are-not-points"),
        pytest.param(TABLE_ROWS, "184", id="backward-pointer-ahead-of-own-index-and-first-bold-wins"),
        pytest.param(CAPITAL_N_NEWEST, "164", id="capital-n-word-ahead-of-the-index-does-not-drop-the-row"),
        pytest.param(ECHO_SHAPE, "190", id="rows-with-a-bold-first-cell-and-no-headings"),
        pytest.param(HEADINGS_ONLY, "139", id="headings-only-shard"),
        pytest.param(CAPS_HANDOFF, "56", id="handoff-heading-excluded-in-any-casing"),
    ],
)
def test_the_probe_returns_the_newest_own_index(tmp_path, shard, expected):
    r = _run(tmp_path, shard)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == expected, f"stdout={r.stdout!r} stderr={r.stderr!r}"


# ─── the script: how it fails ───────────────────────────────────────────────────────────

def test_a_missing_authoritative_read_is_fatal_not_empty(tmp_path):
    """No shard in the store: N is UNALLOCATABLE. rc 1, the reason on stderr, nothing on stdout —
    a caller capturing stdout must never read an error as a number."""
    r = _run(tmp_path, None)
    assert r.returncode == 1
    assert "FATAL: authoritative read of" in r.stderr and "UNALLOCATABLE" in r.stderr
    assert r.stdout.strip() == ""


@pytest.mark.parametrize("args", [(), ("--prior",)])
def test_a_world_without_a_series_folder_answers_none(tmp_path, args):
    """A Mind's own small world keeps no directive-lane series: a normal answer, not a failed read."""
    (tmp_path / "world").mkdir()
    env = {k: v for k, v in os.environ.items() if k != "STORAGE_S3_ENDPOINT_URL"}
    env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp_path / "world"), "MIND_AGENT": "alpha"})
    r = subprocess.run([BASH, SCRIPT.as_posix(), *args], cwd=str(REPO), capture_output=True, text=True, env=env)
    assert (r.returncode, r.stderr) == (0, ""), r.stderr
    assert r.stdout == "series: none (this world keeps no directive-lane series)\n"


def test_an_empty_authoritative_read_is_fatal(tmp_path):
    r = _run(tmp_path, "")
    assert r.returncode == 1
    assert "returned 0 bytes" in r.stderr
    assert r.stdout.strip() == ""


def test_an_unset_agent_is_fatal(tmp_path):
    r = _run(tmp_path, VALUE_ROWS, agent=None)
    assert r.returncode == 1
    assert "MIND_AGENT is unset" in r.stderr
    assert r.stdout.strip() == ""


def test_the_probe_reads_the_store_never_the_mirror():
    """Pinned at SOURCE level: under `STORAGE_BACKEND=local` the file IS the store, so a mirror
    read is indistinguishable from the authoritative one here (g-115-8055, guard-157)."""
    code = [l for l in SCRIPT.read_text(encoding="utf-8").split("\n") if not _is_comment(l) and not l.lstrip().startswith("echo")]
    assert any('backend-cat.sh" cat "$P"' in l for l in code), "no authoritative backend-cat read"
    assert not [l for l in code if "WORLD_PATH" in l or "WORLD_DIR" in l], "script reads the mirror path"


# ─── --prior: the prior point from the same read (LLM-reduction item 395) ───────────────

def test_value_rows_prior_is_the_heading_through_the_next_same_level_heading(tmp_path):
    r = _run(tmp_path, VALUE_ROWS, args=("--prior",))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n") == [
        "202",
        "prior: N=202 heading, shard lines 7-12",
        "### Reading at 2026-10-02 (agent, N=202, since 140)",
        "| field | value |",
        "|---|---|",
        "| **N=202** | the 202nd reading |",
        "| carry | N=203 will re-score this window |",
        "| note | **Population note:** N=250's figures differ |",
        "",
    ]


def test_a_lower_level_heading_stays_inside_the_block(tmp_path):
    """`### Handoff to N=140` sits under `## N=139`: it is part of that point, not its end."""
    r = _run(tmp_path, HEADINGS_ONLY, args=("--prior",))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[:4] == [
        "139", "prior: N=139 heading, shard lines 4-5", "## N=139 — 2026-10-02T17:2x", "### Handoff to N=140"]


def test_table_prior_is_header_separator_and_the_row_whose_own_index_is_n(tmp_path):
    """Row N=183 names N=190 in a later cell and row N=184 is preceded by backward pointers:
    only the row whose OWN index (the leftmost cell-head bold N=) is 184 prints."""
    r = _run(tmp_path, TABLE_ROWS, args=("--prior",))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n") == [
        "184",
        "prior: N=184 table row, shard line 8",
        "| when | share | verdict |",
        "|---|---|---|",
        "| 2026-09-27 | prior points N=181, N=182 | **N=184 — next** | **N=185 — predicted** |",
        "",
    ]


def test_a_table_split_by_a_blank_line_prints_no_other_readings_row_as_its_header(tmp_path):
    """Echo's live shard, 2026-12-22: a blank line inside the table, so the block above row N opens on a data row."""
    shard = ECHO_SHAPE + "\n| **N=191** 2026-10-04 | 30% | an older point |\n| **N=192** n192 |\n"
    r = _run(tmp_path, shard, args=("--prior",))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n") == ["192", "prior: N=192 table row, shard line 9", "| **N=192** n192 |", ""]


def test_an_older_row_that_names_the_newest_n_in_a_later_cell_is_not_printed(tmp_path):
    shard = "| point | share | note |\n|---|---|---|\n| **N=7** | 31% | compare N=8 |\n| **N=8** | 32% | the newest |\n"
    r = _run(tmp_path, shard, args=("--prior",))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n") == [
        "8", "prior: N=8 table row, shard line 4", "| point | share | note |", "|---|---|---|", "| **N=8** | 32% | the newest |", ""]


def test_two_rows_with_the_same_own_index_both_print(tmp_path):
    """A collision (two boxes minted the same N) must be visible, not hidden behind the first row."""
    shard = ECHO_SHAPE + "| **N=190** 2026-10-03 09:00 | 33% | a peer's row |\n"
    r = _run(tmp_path, shard, args=("--prior",))
    assert r.returncode == 0, r.stderr
    out = r.stdout.split("\n")
    assert out[0] == "190"
    assert [l for l in out if l.startswith("prior:")] == [
        "prior: N=190 table row, shard line 6", "prior: N=190 table row, shard line 7"]
    assert "| **N=190** 2026-10-03 09:00 | 33% | a peer's row |" in out


@pytest.mark.parametrize("shard", [VALUE_ROWS, TABLE_ROWS, CAPITAL_N_NEWEST, ECHO_SHAPE, HEADINGS_ONLY, CAPS_HANDOFF])
def test_line_one_is_the_bare_n_and_the_bare_form_is_unchanged(tmp_path, shard):
    bare = _run(tmp_path, shard)
    prior = _run(tmp_path, shard, args=("--prior",))
    assert bare.returncode == prior.returncode == 0
    assert bare.stdout == prior.stdout.split("\n")[0] + "\n"
    assert "prior:" not in bare.stdout
    assert prior.stdout.split("\n")[1].startswith("prior: N=" + bare.stdout.strip() + " ")


def test_a_long_block_is_capped_at_200_lines_with_the_command_for_the_rest(tmp_path):
    shard = "## N=7 — reading\n" + "".join(f"body {i}\n" for i in range(1, 251)) + "## N=6 — older\n"
    r = _run(tmp_path, shard, args=("--prior",))
    assert r.returncode == 0, r.stderr
    out = r.stdout.rstrip("\n").split("\n")
    assert out[:3] == ["7", "prior: N=7 heading, shard lines 1-251", "## N=7 — reading"]
    assert out[201] == "body 199" and "body 200" not in out
    assert out[202] == ("prior: TRUNCATED at 200 of 251 lines; the rest: bash core/scripts/backend-cat.sh cat "
                        "world/knowledge/tree/system/directive-lane-compliance/directive-lane-series-alpha.md "
                        "| sed -n '201,251p'")
    assert len(out) == 203


def test_a_readable_shard_with_no_index_prints_nothing_as_before(tmp_path):
    r = _run(tmp_path, "# Series\nno points yet\n", args=("--prior",))
    assert (r.returncode, r.stdout) == (0, "")


@pytest.mark.parametrize("shard, agent, needle", [
    pytest.param(None, "alpha", "FATAL: authoritative read of", id="missing"),
    pytest.param("", "alpha", "returned 0 bytes", id="empty"),
    pytest.param(VALUE_ROWS, None, "MIND_AGENT is unset", id="no-agent"),
])
def test_prior_never_prints_on_an_unreadable_read(tmp_path, shard, agent, needle):
    """An unreadable shard is FATAL exactly as without --prior: never a confident "no prior point"."""
    r = _run(tmp_path, shard, agent=agent, args=("--prior",))
    assert r.returncode == 1 and needle in r.stderr
    assert r.stdout == ""


# The injected runner: the script copied beside a stub backend-cat.sh that logs each call.
_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_LOG"
if [ -n "${STUB_FAIL:-}" ]; then echo "stub: store unreachable" >&2; exit 1; fi
cat "$STUB_SHARD"
"""


def _run_stubbed(tmp_path: Path, shard: str, *args: str, fail: bool = False, bash_env: str | None = None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "fresh-eyes-series-n.sh").write_bytes(SCRIPT.read_bytes())
    (bin_dir / "backend-cat.sh").write_text(_STUB, encoding="utf-8")
    (tmp_path / "shard.md").write_text(shard, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("STUB_FAIL",)}
    env.update({"MIND_AGENT": "alpha", "STUB_LOG": (tmp_path / "calls.log").as_posix(),
                "STUB_SHARD": (tmp_path / "shard.md").as_posix()})
    if fail:
        env["STUB_FAIL"] = "1"
    if bash_env:
        env["BASH_ENV"] = bash_env
    r = subprocess.run([BASH, (bin_dir / "fresh-eyes-series-n.sh").as_posix(), *args],
                       cwd=str(tmp_path), capture_output=True, text=True, env=env)
    log = tmp_path / "calls.log"
    return r, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])


def test_prior_costs_one_store_read_not_two(tmp_path):
    r, calls = _run_stubbed(tmp_path, VALUE_ROWS, "--prior")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[:2] == ["202", "prior: N=202 heading, shard lines 7-12"]
    assert calls == ["cat world/knowledge/tree/system/directive-lane-compliance/directive-lane-series-alpha.md"]


def test_a_failed_store_read_prints_no_n_and_no_prior(tmp_path):
    r, calls = _run_stubbed(tmp_path, VALUE_ROWS, "--prior", fail=True)
    assert r.returncode == 1 and "UNALLOCATABLE" in r.stderr and "stub: store unreachable" in r.stderr
    assert r.stdout == "" and len(calls) == 1


def test_an_unknown_argument_is_refused_before_any_read(tmp_path):
    r, calls = _run_stubbed(tmp_path, VALUE_ROWS, "--prio")
    assert r.returncode == 2 and "unknown argument: --prio" in r.stderr
    assert r.stdout == "" and calls == []


def test_a_block_that_cannot_be_placed_says_unlocated_never_empty(tmp_path):
    """The locator failing (here: an awk that refuses the locator's `-v` call) must not leave
    a bare N that reads as "no prior point"."""
    # a function through BASH_ENV and not a stub on PATH: Git Bash on Windows puts its own awk first (guard-4445)
    refusing = tmp_path / "refusing-awk.sh"
    refusing.write_bytes(b'awk() { [ "$1" = "-v" ] && return 3; command awk "$@"; }\n')
    r, _ = _run_stubbed(tmp_path, TABLE_ROWS, "--prior", bash_env=refusing.as_posix())
    assert r.returncode == 0, r.stderr
    assert r.stdout == "184\nprior: UNLOCATED (N=184)\n"
