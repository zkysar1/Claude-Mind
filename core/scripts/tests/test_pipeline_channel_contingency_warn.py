"""The measurement_channel VIABILITY warn arm on short-horizon active
hypothesis records (g-115-5618).

The formation gate (_validate_formation_quality, both writers) asked only
"is a channel DECLARED". Four records of this store declare one and still
landed UNRESOLVABLE — three of them naming a data source contingent on work
that had not happened ('post-g-363-85 window >=14d';
'After deploy + analytics-fetch wiring'; 'claimed_by field on a goal not
yet claimed'), one racing two events ('the verdict is which one reports
FIRST', rb-9418's untestable-quiet-window shape). The presence gate let all
four through; this test pins the WARN half that catches the phrasing.

WARN, NOT REFUSE — and the tests pin that distinction because it is the
whole decision (g-115-5618: the goal's outcomes read 'refused OR warned',
and the census argument that made warn the choice lives in
_pipeline_fields.py's module docstring): a phrasing screen over free text
must not refuse a channel the corpus shows is legitimate. So:
  - the helper RETURNS the fired families (assertable without stderr);
  - the CLI mirror validator WARNS on stderr and does NOT raise;
  - a valid existing-source channel is SILENT and returns None;
  - scope parity with the presence gate: the check is a no-op outside
    short+active, and update-field never runs it.

Specimens are the store's own archived strings (read via pipeline-read.sh),
grounded in world/pipeline-archive.jsonl; valid channels are shapes drawn
from the same corpus that DO resolve.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pipeline  # noqa: E402
import _pipeline_fields  # noqa: E402


def _active_short_rec(rec_id: str, channel: str) -> dict:
    """A short-horizon active record that passes every EXISTING check;
    only the measurement_channel phrasing varies."""
    return {
        "id": rec_id,
        "title": "channel viability fixture hypothesis",
        "stage": "active",
        "horizon": "short",
        "type": "calibration",
        "confidence": 0.5,
        "category": "framework-patterns",
        "formed_date": "2026-10-19",
        "position": "YES — a position long enough to be a genuine claim",
        "claim": "A claim long enough to clear the twenty-char floor",
        "resolves_by": "2026-10-26",
        "resolution_criteria": "The channel settles CONFIRMED or FALSIFIED",
        "measurement_channel": channel,
    }


# Real archived specimens of THIS store (pipeline-archive.jsonl).
F1_CONTINGENT = "AyoaiWebAnalytics direct-bucket share, post-g-363-85 window >=14d"
F1_AFTER_DEPLOY = ("After deploy + analytics-fetch wiring: read the daily "
                   "direct-bucket share from the analytics log")
F1_NOT_YET = "claimed_by field on a goal not yet claimed in aspirations.jsonl"
F2_EVENT_RACE = ("TWO channels, and the verdict is which one reports FIRST. "
                 "(1) CI: the sweeper job log. (2) PRODUCTION: the sweep timer")
F3_AGENT_LOCAL = "agents/alpha/sessions/5af0e472956d/scratch/probe-notes.jsonl"

VALID_CHANNELS = [
    # existing-source shapes from the same corpus that DO resolve:
    "pipeline-read.sh --stage active --count | jq '.active'",
    "git log --oneline -20 mind_api/src/world/",
    "pytest core/scripts/tests/test_pipeline_unknown_field_warn.py -q",
    "the live pipeline-meta.json stage_counts block",
]


# ---------------------------------------------------------------------------
# Shared helper — fired families, no raise
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("channel,expected", [
    (F1_CONTINGENT, {"contingent-on-future-work"}),
    (F1_AFTER_DEPLOY, {"contingent-on-future-work"}),
    (F1_NOT_YET, {"contingent-on-future-work"}),
    (F2_EVENT_RACE, {"event-race"}),
    (F3_AGENT_LOCAL, {"agent-local-path"}),
])
def test_helper_returns_fired_family(channel, expected):
    fired = _pipeline_fields.check_measurement_channel_contingency(
        _active_short_rec("2026-10-19_chan-viability-fixture", channel),
        source="test")
    assert fired is not None
    assert set(fired) == expected


def test_helper_fires_every_family_that_matches():
    """One record can be both contingent AND an event race."""
    rec = _active_short_rec(
        "2026-10-19_chan-viability-multi",
        "post-deploy: which of the two logs reports first")
    fired = _pipeline_fields.check_measurement_channel_contingency(
        rec, source="test")
    assert set(fired) == {"contingent-on-future-work", "event-race"}


@pytest.mark.parametrize("channel", VALID_CHANNELS)
def test_helper_returns_none_for_valid_existing_source(channel):
    """The false-positive guard: a channel that names data that EXISTS NOW
    must not warn — a warn that fires on healthy records gets silenced."""
    rec = _active_short_rec("2026-10-19_chan-viability-valid", channel)
    assert _pipeline_fields.check_measurement_channel_contingency(
        rec, source="test") is None


def test_helper_is_silent_for_valid_channel(capsys):
    rec = _active_short_rec("2026-10-19_chan-viability-valid",
                            VALID_CHANNELS[0])
    _pipeline_fields.check_measurement_channel_contingency(rec, source="test")
    assert "[pipeline-channel-viability]" not in capsys.readouterr().err


def test_helper_emits_one_line_on_warn(capsys):
    rec = _active_short_rec("2026-10-19_chan-viability-fixture", F1_CONTINGENT)
    _pipeline_fields.check_measurement_channel_contingency(rec, source="test")
    err = capsys.readouterr().err
    assert err.count("[pipeline-channel-viability]") == 1
    assert "contingent-on-future-work" in err


# ---------------------------------------------------------------------------
# Scope parity with the presence gate (short + active only)
# ---------------------------------------------------------------------------

def test_helper_noop_when_not_short_horizon():
    rec = _active_short_rec("2026-10-19_chan-viability-long",
                            F1_CONTINGENT)
    rec["horizon"] = "long"
    assert _pipeline_fields.check_measurement_channel_contingency(
        rec, source="test") is None


def test_helper_noop_when_not_active():
    rec = _active_short_rec("2026-10-19_chan-viability-discovered",
                            F1_CONTINGENT)
    rec["stage"] = "discovered"
    assert _pipeline_fields.check_measurement_channel_contingency(
        rec, source="test") is None


def test_helper_noop_when_channel_missing():
    """The presence gate owns the missing/short-channel case — the
    viability check must not fire where presence does not."""
    rec = _active_short_rec("2026-10-19_chan-viability-missing", "")
    assert _pipeline_fields.check_measurement_channel_contingency(
        rec, source="test") is None


# ---------------------------------------------------------------------------
# CLI mirror validator: WARNS on stderr, does NOT raise (refusal guard)
# ---------------------------------------------------------------------------

def test_cli_mirror_warns_on_contingent_channel(capsys):
    rec = _active_short_rec("2026-10-19_chan-viability-cli", F1_CONTINGENT)
    pipeline.validate_formation_quality(rec)  # must not raise
    err = capsys.readouterr().err
    assert "[pipeline-channel-viability]" in err
    assert "contingent-on-future-work" in err


def test_cli_mirror_silent_for_valid_channel(capsys):
    rec = _active_short_rec("2026-10-19_chan-viability-cli-valid",
                            VALID_CHANNELS[0])
    pipeline.validate_formation_quality(rec)  # must not raise
    assert "[pipeline-channel-viability]" not in capsys.readouterr().err


def test_cli_mirror_still_refuses_missing_channel():
    """The presence gate is untouched: a short/active record with no
    channel still raises ValueError exactly as before g-115-5618."""
    rec = _active_short_rec("2026-10-19_chan-viability-nochan", "")
    with pytest.raises(ValueError, match="Missing measurement_channel"):
        pipeline.validate_formation_quality(rec)


# ---------------------------------------------------------------------------
# Parity: both writers share the one implementation (guard-2323)
# ---------------------------------------------------------------------------

def test_both_writers_share_one_implementation():
    from mind_api.src.world import pipeline_write

    assert pipeline_write.check_measurement_channel_contingency is (
        _pipeline_fields.check_measurement_channel_contingency)
