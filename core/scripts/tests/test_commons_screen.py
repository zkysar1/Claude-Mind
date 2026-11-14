"""Tests for commons_screen.py - this world's local copy of the commons gateway's leakage test.

The screen is the layer between a lesson and the wire: whatever it passes may be sent, so each
detector is pinned with a positive example (must fire) AND a near-miss (must not), because a
detector that fires on everything certifies nothing (guard-1943), and one that never fires
certifies the same. The port is complete (SCREEN_COMPLETE is True): these tests pin each detector
by example, and test_commons_screen_parity.py holds the whole port to what the real gateway answers.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_screen.py -q
"""

from __future__ import annotations

import base64
import math
import sys
from collections import Counter
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_screen as screen  # noqa: E402


def _hits(text: str) -> list:
    return screen.residual_hits(screen.leakage_text({"lesson": text}))


# (kind, a text that must fire it, a near-miss that must not fire THAT kind)
CASES = [
    ("EMAIL", "write to bob.smith@example.org today", "write to bob dot smith at example"),
    ("URL", "see https://docs.example.org/page for more", "see the docs page for more"),
    ("UUID", "request 3f2504e0-4f89-41d3-9a0c-0305e82c3301 failed", "request 3f2504e0-4f89 failed"),
    ("IP", "the host 10." "20.30.40 timed out", "version 10.20.30 timed out"),
    ("PHONE", "call 415-555-0134 now", "call 415-555 now"),
    ("MONEY", "it cost $87.42 in total", "it cost eighty dollars in total"),
    ("PATH", "edit /etc/app/config now", "edit the a/b setting now"),
    ("ID", "commit 0123456789abcdef landed", "commit 0123456789a landed"),
    ("SSN", "number 123-45-6789 appears", "number 123-45-678 appears"),
    ("CREDIT_CARD", "card 4111 1111 1111 1111 on file", "card 4111 1111 1111 1112 on file"),
    ("HIGH_ENTROPY_TOKEN", "token aB3dE7fG9hJ2kL4mN6pQ8rS0 here", "token plain-words-joined-by-hyphens here"),
    ("PERSON_NAME", "ask Jane Smith about it", "ask the team about it"),
    ("STREET_ADDRESS", "meet at 1600 Pennsylvania Avenue today", "version 1600 of the Avenue guide"),
    ("GEO_COORDINATE", "lat: 37.7749 was logged", "latency: 37 ms was logged"),
    ("INTL_PHONE", "call +44 20 7946 0958 now", "call +44 now"),
    ("DATE_OF_BIRTH", "DOB: 1990-04-12 on file", "built 2024-05-17 by the pipeline"),
    ("BANK_ACCOUNT", "account number: 12345678 shown", "the account was closed"),
    ("DEVICE_ID", "device id: ab12cd34ef56 seen", "device id handling changed"),
    ("FOREIGN_CURRENCY", "paid EUR 120 for it", "the euro rose today"),
    ("HOSTNAME", "connect to db.internal now", "connect to the database now"),
    ("EMPLOYEE_ID", "employee id: AB1234 filed", "employee identification rules"),
    ("PASSPORT", "passport no: X1234567 seen", "passport office hours"),
    ("SOCIAL_HANDLE", "twitter handle is @jane_doe here", "the social media team is large"),
    ("USERNAME", "username: jdoe42 was logged", "the username field was logged"),
]


@pytest.mark.parametrize("kind,positive,near_miss", CASES, ids=[c[0] for c in CASES])
def test_each_detector_fires_on_its_own_shape_and_not_on_the_near_miss(kind, positive, near_miss):
    assert kind in _hits(positive)
    assert kind not in _hits(near_miss)


def test_every_ported_kind_has_a_case_so_none_is_untested():
    # per kind: a kind with several table entries (HOSTNAME has six) is pinned entry by entry
    # by the goldens, whose every entry is needed by at least two cases
    assert {k for k, _ in screen.RESIDUAL_PATTERNS} == {c[0] for c in CASES}


def test_luhn_check_accepts_valid_and_rejects_invalid_and_short():
    assert screen.luhn_check("4111 1111 1111 1111")
    assert not screen.luhn_check("4111 1111 1111 1112")
    assert not screen.luhn_check("1234")


def test_entropy_ignores_words_joined_by_separators_and_flags_random_runs():
    assert not screen.is_high_entropy_token("alpha-beta-gamma-delta-epsilon")
    assert not screen.is_high_entropy_token("short_token")
    assert screen.is_high_entropy_token("aB3dE7fG9hJ2kL4mN6pQ8rS0")


@pytest.mark.parametrize("signature,opaque", [
    ("mind-ops-abcdefghijklmnop", True),       # letters joined by - : not scanned as prose
    ("0123456789abcdef", True),                # the engine's 16-hex content hash
    ("zds:omni:some-lesson", False),           # ns:kind:id is scanned like any text
    ("mind-ops-abc123", False),                # a digit makes it prose
    ("4111111111111111", False),               # 16 digits that pass Luhn are not a hash
])
def test_opaque_signature_shapes(signature, opaque):
    assert screen.is_opaque_signature(signature) is opaque


def test_leakage_text_scans_a_non_opaque_signature_and_every_id_field():
    base = {"lesson": "plain", "tags": ["alpha"], "signature": "mind-ops-abcdefghijklmnop"}
    assert "mind-ops" not in screen.leakage_text(base)             # opaque: left out of the scan
    scanned = screen.leakage_text({**base, "signature": "ns:kind:bob@example.org"})
    assert "bob@example.org" in scanned                            # not opaque: scanned
    ids = screen.leakage_text({"lesson": "x", "sourceTraceIds": ["bob@example.org"], "contributorIds": ["10." "1.2.3"]})
    assert "bob@example.org" in ids and "10." "1.2.3" in ids


def test_leakage_test_normalises_fullwidth_characters_before_scanning():
    fullwidth = "".join(chr(ord(c) + 0xFEE0) for c in "bob@example.org")   # U+FF42 ... : NFKC folds these to ASCII
    assert fullwidth != "bob@example.org"
    assert not screen.leakage_test({"lesson": fullwidth})[0]


def test_leakage_test_reasons_name_the_kind_and_never_the_matched_text():
    ok, reasons = screen.leakage_test({"lesson": "write to bob.smith@example.org"})
    assert not ok and reasons == ["Residual EMAIL detected: [EMAIL:len=21]"]
    assert "bob" not in " ".join(reasons)
    assert screen.leakage_test({"lesson": "nothing concrete here"}) == (True, [])


def test_a_secret_is_named_by_detector_first_and_never_quoted():
    fabricated = "AK" + "IA" + "ZZZZTESTFAKE0000"     # the shape, assembled here so no literal rides in the file
    ok, reasons = screen.leakage_test({"lesson": f"the key {fabricated} was pasted and plain-words are here"})
    assert not ok and reasons == ["Secret/credential detected: aws-access-key"]
    assert fabricated not in " ".join(reasons)
    assert screen.secret_findings(f"x {fabricated} y") == ["aws-access-key"]
    assert screen.leakage_test({"lesson": "the key was rotated yesterday"}) == (True, [])
    both = screen.leakage_test({"lesson": f"{fabricated} mail bob.smith@example.org"})[1]
    assert both[0].startswith("Secret/credential detected") and both[1].startswith("Residual EMAIL")


def test_the_port_declares_itself_complete_and_names_its_source():
    assert screen.SCREEN_COMPLETE is True
    assert "lodestar-commons" in screen.SCREEN_SOURCE


def test_whitespace_is_the_javascript_set_not_pythons():
    bom, nel = chr(0xFEFF), chr(0x85)
    assert "PHONE" in _hits(f"call 415{bom}555{bom}0134 now")       # JavaScript's \s takes U+FEFF
    assert "PHONE" not in _hits(f"call 415{nel}555{nel}0134 now")   # and not U+0085, which Python's \s takes


def test_a_match_is_measured_in_utf16_code_units_like_the_gateway_measures_it():
    astral = chr(0x1F600)        # one character here, two code units there
    reasons = screen.leakage_test({"lesson": f"see https://a.example/{astral} now"})[1]
    assert "Residual URL detected: [URL:len=20]" in reasons


# ECMAScript's WhiteSpace and LineTerminator productions, which is all that \s is: tab, VT, FF, space, NBSP,
# the byte-order mark, every Zs character (U+1680, U+2000-U+200A, U+202F, U+205F, U+3000), LF, CR, LS and PS
JS_SPACE = [0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0xA0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029,
            0x202F, 0x205F, 0x3000, 0xFEFF]
# look-alikes, and the characters Python's \s takes that JavaScript's does not
NOT_JS_SPACE = [0x08, 0x0E, 0x1C, 0x1D, 0x1E, 0x1F, 0x85, 0xAD, 0x180E, 0x200B, 0x200C, 0x200D, 0x2060, 0x2800, 0x3001]


@pytest.mark.parametrize("code,is_space", [(c, True) for c in JS_SPACE] + [(c, False) for c in NOT_JS_SPACE],
                         ids=[f"space-{c:04x}" for c in JS_SPACE] + [f"not-{c:04x}" for c in NOT_JS_SPACE])
def test_backslash_s_is_exactly_the_ecmascript_white_space(code, is_space):
    # residual_hits does not normalise, so NFKC does not first fold NBSP, the U+2000 block, U+202F, U+205F
    # and U+3000 to a plain space: this pins the set itself, where the test above pins it through the gate
    # (which only the characters NFKC leaves alone can show)
    sep = chr(code)
    assert ("PHONE" in screen.residual_hits(f"call 415{sep}555{sep}0134 now")) is is_space


def _entropy(text: str) -> float:
    """Shannon entropy, written here so the fixtures below do not lean on the module under test."""
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in Counter(text).values())


# 20 or more of [A-Za-z0-9+/=_-], a digit among them: the entropy alone decides HIGH_ENTROPY_TOKEN, at 3.5
UNDER_BAR = "5BB444cc2001111FF66e33hhh"                 # 3.46
ON_BAR = "aaaaaaaabb11cc22dd33ee44ff55gg66"             # exactly 3.5: one symbol at 1/4 and twelve at 1/16
OVER_BAR = "ddFFFFFffbb333338a7IIhh05gggg2"             # 3.53


def test_the_residual_entropy_bar_is_three_and_a_half_and_a_token_on_it_counts():
    assert 3.4 < _entropy(UNDER_BAR) < 3.5 and _entropy(ON_BAR) == 3.5 and 3.5 < _entropy(OVER_BAR) < 3.6
    assert "HIGH_ENTROPY_TOKEN" not in screen.residual_hits(UNDER_BAR)
    assert "HIGH_ENTROPY_TOKEN" in screen.residual_hits(ON_BAR)
    assert "HIGH_ENTROPY_TOKEN" in screen.residual_hits(OVER_BAR)


KEY = "AK" + "IA" + "ZZZZTESTFAKE0000"     # the shape of a cloud access key, assembled here so no literal rides in the file


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _embedded(text: str) -> list:
    return [name for name in screen.secret_findings(text) if name.startswith("base64-embedded:")]


def test_a_base64_candidate_is_twenty_four_characters_or_more():
    long_enough = _b64(("http://" + "u:p" + "@host.io").encode())      # 18 bytes: 24 characters
    too_short = _b64(("http://" + "u:p" + "@h.io").encode())          # 15 bytes: 20 characters
    assert len(long_enough) == 24 and len(too_short) == 20
    assert _embedded(f"note {long_enough} end") == ["base64-embedded:url-credential"]
    assert _embedded(f"note {too_short} end") == []


def test_a_base64_payload_must_be_ninety_percent_printable_counted_in_utf16_units():
    def embedded_with(tail: bytes) -> list:
        return _embedded(f"x {_b64(KEY.encode() + tail)} y")
    assert embedded_with(b"") == ["base64-embedded:aws-access-key"]
    assert embedded_with(b"\x7f") == ["base64-embedded:aws-access-key"]         # 20 of 21
    assert embedded_with(b"\xff\xff") == ["base64-embedded:aws-access-key"]     # 20 of 22: each bad byte is one U+FFFD
    assert embedded_with(b"\x7f\x7f\x7f") == []                                 # 20 of 23: DEL is not printable
    assert embedded_with(b"\xff\xff\xff") == []                                 # and a bad byte is replaced, not dropped


def test_a_token_under_both_bearer_and_basic_is_one_finding_not_two():
    token = "abcd" * 6
    assert screen.secret_findings(f"Bearer {token} then Basic {token}") == ["auth-bearer-basic"]


def test_the_secret_scan_counts_code_units_like_the_gateway():
    emoji = chr(0x1F600)        # two code units there, so four of them clear the {8,} of a query secret
    assert screen.secret_findings("see ?token=" + emoji * 4) == ["url-query-secret"]
    assert screen.secret_findings("see ?token=" + emoji * 3) == []


def test_the_secret_scan_normalises_its_own_input():
    fullwidth = "".join(chr(ord(c) + 0xFEE0) for c in KEY)
    assert screen.secret_findings(f"the key {fullwidth} here") == ["aws-access-key"]


def test_patterns_are_ascii_dialect_like_the_javascript_source():
    # \d, \w and \b are ASCII in the source; an Arabic-Indic digit run (no NFKC fold to ASCII) is not
    # a phone number, while the same shape in ASCII digits is: the positive control for the line above.
    assert "PHONE" in _hits("call 415-555-0134 now")
    assert "PHONE" not in _hits("call ٤١٥-٥٥٥-٠١٣٤ now")
