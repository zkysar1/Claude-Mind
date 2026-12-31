"""felt-sense Phase 7's Material (Self-edit) steps load on demand.

The steps that followed the Material classification (read the current Self, change it
with last_updated and last_update_trigger in the same edit, finalize the stub with
evolution-complete.sh) moved word for word into core/config/felt-sense-material-lane.md.
The skill keeps the classification and a pointer. verify-learning row 10003 checks every
self.md edit site for both front-matter fields; the moved site only stays covered if the
new file is on that row's sites list. These tests read the checked-in text only.
"""
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "felt-sense-checkin" / "SKILL.md"
LANE = REPO / "core" / "config" / "felt-sense-material-lane.md"
VLC = REPO / "core" / "config" / "verify-learning-checks.jsonl"
SITE_RE = re.compile(r"Edit[^\n]*self\.md[^\n]*")  # row 10003's own pattern


def _read(p):
    return p.read_text(encoding="utf-8")


def _row_10003():
    rows = [json.loads(ln) for ln in _read(VLC).splitlines() if ln.strip()]
    hits = [r["raw"] for r in rows if "every Edit agents/<agent>/self.md site" in r["raw"]]
    assert len(hits) == 1, len(hits)
    return hits[0]


def test_skill_keeps_the_classification_and_points_at_the_lane():
    s = _read(SKILL)
    phase7 = s[s.index("## Phase 7: Felt Sense"):s.index("## Phase 8: Record the Tick")]
    flat = " ".join(phase7.split())
    assert ("- **Material** (new primary drive, role change, added/removed operating "
            "principle or agent-provisionable action, multi-paragraph rewrite): "
            "Read `core/config/felt-sense-material-lane.md` and follow it") in flat
    assert "`evolution-complete.sh --latest-stub agent_self`" in phase7
    for kept in ("- **Cosmetic** (typo, wording, formatting)", "- **Nothing surfaces**"):
        assert kept in phase7, kept
    for gone in ("last_update_trigger: felt-sense-material", "--signal-source felt-sense-material",
                 "SELF EVOLUTION (material via felt-sense, audited)"):
        assert gone in _read(LANE) and gone not in s, gone
    assert not SITE_RE.search(s)  # the edit site now lives in the lane file


def test_lane_holds_the_edit_with_both_fields_and_the_finalize_call():
    lane = _read(LANE)
    assert ".claude/skills/felt-sense-checkin/SKILL.md Phase 7" in lane
    m = list(SITE_RE.finditer(lane))
    assert len(m) == 1, len(m)
    window = lane[m[0].start():m[0].start() + 400]
    assert "last_updated: <today (YYYY-MM-DD)>" in window
    assert "last_update_trigger: felt-sense-material" in window
    for lit in ("Bash: bash core/scripts/evolution-complete.sh \\", "--latest-stub agent_self \\",
                '"type":"felt_sense_finding"'):
        assert lit in lane, lit


def test_row_10003_lists_the_lane_and_every_listed_site_passes():
    raw = _row_10003()
    sites = re.findall(r"'([^']+\.md)'", raw[raw.index("sites=["):raw.index("];")])
    assert "core/config/felt-sense-material-lane.md" in sites
    assert ".claude/skills/felt-sense-checkin/SKILL.md" in sites
    assert f"PASS: all {len(sites)} self.md edit sites" in raw
    fail = []
    for p in sites:
        text = (REPO / p).read_text(encoding="utf-8")
        for m in SITE_RE.finditer(text):
            for fld in ("last_updated", "last_update_trigger"):
                if fld not in text[m.start():m.start() + 400]:
                    fail.append(f"{p}@{m.start()}: missing {fld}")
    assert not fail, fail
