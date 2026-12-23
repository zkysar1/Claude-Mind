"""Every part of the precheck digest must fit in one Read.

aspirations-precheck loads its phase bodies from the digest
(core/config/aspirations-precheck-digest*.md) through load-precheck-digest.sh,
which hands the paths to context-reads check-file. A Read that comes back cut
short never counts as loaded, so a digest part larger than one Read is reloaded
every iteration and its tail is never seen whole. At 118,952 bytes the single
digest was about twice the cap; it is now three parts (g-115-6583 follow-up).

WHY 58,000 BYTES: the Read cap is ~25,000 TOKENS, not bytes. foxtrot's self.md
truncated at 65,535 B returning 25,082 tokens (g-115-7060), which pins dense
markdown at 2.613 B/tok, so ~65,320 B is the true edge. 58,000 B is the same
safe ceiling core/config/hot-path-budget.yaml uses for identity files, with room
left for an id-dense edit.

The fix when this fails is to split the part that grew (a new
aspirations-precheck-digest-<N>.md, its SKILL.md pointers naming
load-precheck-digest.sh <N>), never to raise the limit.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

ROOT =Path(__file__).resolve().parents[3]
CONFIG = ROOT / "core" / "config"
LOADER = ROOT / "core" / "scripts" / "load-precheck-digest.sh"
ONE_READ_BYTES = 58_000


def _parts() -> list[Path]:
    first = CONFIG / "aspirations-precheck-digest.md"
    return [first] + sorted(CONFIG.glob("aspirations-precheck-digest-[0-9]*.md"))


def test_every_part_fits_one_read():
    parts = _parts()
    assert len(parts) >= 3, f"expected the three-part digest, found {[p.name for p in parts]}"
    too_big = {p.name: p.stat().st_size for p in parts if p.stat().st_size >= ONE_READ_BYTES}
    assert not too_big, (
        f"digest part(s) at or over {ONE_READ_BYTES} B (one Read): {too_big}. "
        "Split the part that grew; do not raise the limit."
    )


def test_parts_are_numbered_without_gaps():
    numbered = sorted(int(p.stem.rsplit("-", 1)[1]) for p in _parts()[1:])
    assert numbered == list(range(2, len(numbered) + 2)), numbered


def test_loader_lists_every_part_and_each_part_by_number():
    # Probe the loader's argument handling only; check-file reports a path as
    # untracked when nothing recorded a read of it, which is the case here.
    run = lambda *a: subprocess.run([BASH, LOADER.as_posix(), *a], cwd=ROOT,
                                     capture_output=True, text=True, timeout=60)
    parts = _parts()
    every = run()
    assert every.returncode == 0, every.stderr
    for p in parts:
        assert p.name in every.stdout, (p.name, every.stdout)
    for n, p in enumerate(parts, start=1):
        one = run(str(n))
        assert one.returncode == 0, one.stderr
        assert p.name in one.stdout and one.stdout.count("aspirations-precheck-digest") == 1, one.stdout
    assert run(str(len(parts) + 1)).returncode == 2
    assert run("x").returncode == 2


# --- `--section`: one body instead of the whole part (research item 365) ---
#
# A finding needs one 2-4 KB section; the part is 25-52 KB. The loader prints the
# section whose heading id equals the argument exactly, and records the read under
# `<part path>#<id>` so the part itself still counts as unread. Each test runs the
# real loader and context-reads.py against a throwaway agent dir (MIND_AGENT_DIR),
# so no live tracker is read or written.

import os  # noqa: E402
import re  # noqa: E402

from test_precheck_digest_pointer_integrity import POINTER_PART, SKILL  # noqa: E402

CONTEXT_READS = ROOT / "core" / "scripts" / "context-reads.py"
HEADING = re.compile(r"^##\s+(.+?)\s*$")


def _env(tmp_path: Path) -> dict:
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    (agent / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_SID", "MIND_AGENT", "HOOK_PATHS_FROM_FILES")}
    env["MIND_AGENT_DIR"] = str(agent)
    return env


def _loader(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, LOADER.as_posix(), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def _tracker(env: dict) -> list[str]:
    tp = Path(env["MIND_AGENT_DIR"]) / "session" / "context-reads.txt"
    return tp.read_text(encoding="utf-8").splitlines() if tp.exists() else []


def _cr(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["python3", CONTEXT_READS.as_posix(), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def _sections(part: Path) -> dict[str, str]:
    """An independent oracle: id -> the section's text, heading to next `## `."""
    out, cur = {}, None
    for line in part.read_text(encoding="utf-8").splitlines():
        m = HEADING.match(line)
        if m:
            cur = m.group(1).split(":")[0].strip()
            out[cur] = []
        if cur is not None:
            out[cur].append(line)
    return {k: "\n".join(v).rstrip("\n") + "\n" for k, v in out.items()}


def test_section_prints_its_own_text_and_nothing_else(tmp_path):
    part = _parts()[2]
    want = _sections(part)["Phase 0.5b.2"]
    r = _loader(_env(tmp_path), "3", "--section", "Phase 0.5b.2")
    assert r.returncode == 0, r.stderr
    assert r.stdout == want, r.stdout[:400]
    assert r.stdout.startswith("## Phase 0.5b.2: ")
    assert len(r.stdout.encode()) < part.stat().st_size // 10


def test_every_skill_pointer_loads_its_section(tmp_path):
    """Every `▸ Body` line in the SKILL is `load-precheck-digest.sh <N> --section
    '<§ id>'`: each one must print its body."""
    pairs = sorted({(int(n), sec) for n, sec in POINTER_PART.findall(SKILL.read_text(encoding="utf-8"))})
    assert len(pairs) > 30, pairs
    parts = _parts()
    for n, sec in pairs:
        r = _loader(_env(tmp_path / f"{n}-{len(sec)}-{abs(hash(sec))}"), str(n), "--section", sec)
        assert r.returncode == 0, (n, sec, r.stderr)
        assert r.stdout == _sections(parts[n - 1])[sec], (n, sec)


def test_second_call_prints_nothing_and_says_so(tmp_path):
    env = _env(tmp_path)
    first = _loader(env, "3", "--section", "Phase 0-pre5")
    assert first.returncode == 0 and first.stdout.startswith("## Phase 0-pre5"), first.stderr
    again = _loader(env, "3", "--section", "Phase 0-pre5")
    assert again.returncode == 0, again.stderr
    assert again.stdout == "" and "already in context" in again.stderr, (again.stdout, again.stderr)
    # A different section of the same part is still unread.
    other = _loader(env, "3", "--section", "Phase 0-pre6")
    assert other.returncode == 0 and other.stdout.startswith("## Phase 0-pre6"), other.stderr


def test_section_read_is_not_recorded_as_a_whole_read(tmp_path):
    """The pseudo-path entry must leave the part unread for check-file, for the
    blocking dedup gate, and in both of the tracker's full and partial forms."""
    env = _env(tmp_path)
    part = _parts()[2]
    assert _loader(env, "3", "--section", "Phase 0-pre5").returncode == 0
    resolved = str(part.resolve()).replace("\\", "/")
    lines = _tracker(env)
    assert resolved + "#Phase 0-pre5" in lines, lines
    assert resolved not in lines and "#partial:" + resolved not in lines, lines
    assert _loader(env, "3").stdout.strip().endswith(part.name)
    gate = _cr(env, "gate", str(part))
    assert gate.returncode == 0, gate.stderr


def test_part_already_read_whole_prints_no_section(tmp_path):
    env = _env(tmp_path)
    part = _parts()[2]
    assert _cr(env, "record", str(part)).returncode == 0
    r = _loader(env, "3", "--section", "Phase 0-pre5")
    assert r.returncode == 0 and r.stdout == "", r.stdout[:200]
    assert "part 3 is already in context" in r.stderr, r.stderr


def test_ranged_read_of_the_part_does_not_count_as_the_section(tmp_path):
    env = _env(tmp_path)
    assert _cr(env, "record", "--partial", str(_parts()[2])).returncode == 0
    r = _loader(env, "3", "--section", "Phase 0-pre5")
    assert r.returncode == 0 and r.stdout.startswith("## Phase 0-pre5"), r.stderr


def test_a_tracker_that_fails_open_never_hides_the_body(tmp_path):
    """context-reads.py exits 0 with no output when it raises, which on its own
    would read as "already in context". The never-recorded probe key tells the
    two apart, so a broken tracker prints the body instead of nothing."""
    env = _env(tmp_path)
    (Path(env["MIND_AGENT_DIR"]) / "session" / "context-reads.txt").mkdir()
    broken = _cr(env, "check-file", str(_parts()[2]))
    assert broken.returncode == 0 and broken.stdout == "", broken.stdout  # the hazard, shown
    for _ in range(2):
        r = _loader(env, "3", "--section", "Phase 0-pre5")
        assert r.returncode == 0 and r.stdout.startswith("## Phase 0-pre5"), (r.stdout[:200], r.stderr)


def test_unknown_or_inexact_id_exits_2_with_the_ids(tmp_path):
    env = _env(tmp_path)
    for bad in ("Phase 0.5b", "phase 0.5b.2", "Phase 0.5b.2 ", "0.5b.2",
                "Phase 0.5b.2: Dependency Timeout Escalation", "Phase 0.5b.17"):
        r = _loader(env, "3", "--section", bad)
        assert r.returncode == 2, (bad, r.returncode, r.stdout[:200])
        assert r.stdout == "", bad
        assert f"no section '{bad}' in part 3" in r.stderr and "  Phase 0.5b.2\n" in r.stderr, r.stderr
    # Even with the part already in context: a stale pointer never passes silently.
    assert _cr(env, "record", str(_parts()[2])).returncode == 0
    assert _loader(env, "3", "--section", "Phase 9.9").returncode == 2


def test_section_usage_errors_exit_2(tmp_path):
    env = _env(tmp_path)
    for args in (("3", "--section"), ("3", "--section", ""), ("all", "--section", "Phase 0-pre5"),
                 ("3", "--sect", "Phase 0-pre5"), ("3", "--section", "Phase 0-pre5", "extra"),
                 ("--section", "Phase 0-pre5"), ("9", "--section", "Phase 0-pre5")):
        r = _loader(env, *args)
        assert r.returncode == 2 and r.stdout == "", (args, r.returncode, r.stdout[:200])
