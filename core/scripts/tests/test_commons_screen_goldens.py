"""Tests for the commons-screen parity goldens (, unit U2-goldens).

WHAT IS PINNED. fixtures/commons-screen-goldens.json records what the commons
gateway's REAL compiled privacy gate answers over a designed corpus;
fixtures/commons-screen-goldens.cjs generates it. A Python port of that gate is
correct when it reproduces the recorded verdicts. These tests prove the file is
a sound yardstick before any port is measured against it, and they need no node
and no gateway checkout. The one test that regenerates the file needs both and
skips without them.

WHAT EACH TEST GUARDS (every one was mutation-proved):
  generator hash   the JSON was produced by the generator now committed
  bytes            pure ASCII and no credential-shaped literal, so the
                   commit-time secret scanner stays quiet without an allowlist
  schema, counts   every field a port's harness reads exists and the recorded
                   counts are true
  reason shapes    the two reason forms, the secret reason first, residual
                   reasons in table order
  coverage         every residual-table entry is needed by at least two cases,
                   every secret detector and base64 depth is reached
  families         the Python-versus-JavaScript trap families keep their size
  text assembly    an independent re-implementation of the gate's text assembly
                   reproduces every recorded text hash, so a disagreement a
                   port reports is a matching disagreement and not an assembly one
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import unicodedata
from functools import lru_cache
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOLDENS = FIXTURES / "commons-screen-goldens.json"
GENERATOR = FIXTURES / "commons-screen-goldens.cjs"

PATTERN_KEYS = {"context", "approach", "outcome", "lesson", "tags", "signature",
                "sourceTraceIds", "contributorIds"}
CASE_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SECRET_REASON = re.compile(r"^Secret/credential detected: (?P<names>[a-z0-9:-]+(?:, [a-z0-9:-]+)*)$")
RESIDUAL_REASON = re.compile(r"^Residual (?P<kind>[A-Z_]+) detected: \[(?P=kind):len=(?P<n>[0-9]+)\]$")

# The shapes the commit-time scanner refuses, plus the key-block headers. The
# test writes them as patterns, so this file never holds a literal of its own.
BLOCKED_SHAPES = [
    r"(?:AKIA|ASIA)[0-9A-Z]{16}",
    r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"-----(?:BEGIN|END) [A-Z ]*PRIVATE KEY-----",
]

TOP_LEVEL_DETECTORS = {
    "aws-access-key", "jwt", "pem-private-key", "generic-api-key", "url-credential",
    "url-query-secret", "auth-bearer-basic", "aws-secret-key-candidate", "high-entropy-token",
}

# Case-id prefix -> the fewest cases the family may hold. Each family is a place
# a JavaScript regex or string rule and its natural Python spelling disagree, so
# losing cases from one silently narrows what the corpus can catch.
FAMILY_FLOORS = {
    "dialect-ws-": 22,               # JavaScript \s is the Unicode set, not the ASCII one
    "dialect-secret-ws-": 5,         # the same, inside the secret scan
    "dialect-utf16-": 5,             # lengths and bounded windows count UTF-16 code units
    "dialect-case-": 7,              # /i without the unicode flag does not fold the dotless i
    "dialect-secret-case-": 3,
    "dialect-lookbehind-": 11,       # two lookbehinds have variable width
    "dialect-word-boundary-": 2,     # \b and \w are ASCII
    "signature-": 16,                # whole-string anchors: a trailing newline is not "the end"
    "nfkc-": 11,                     # NFKC runs before every pattern
    "base64-depth-": 4,              # decode depth stops at three
    "base64-printable-ratio-": 4,    # 90% printable, counted over UTF-16 code units
    "base64-low-entropy-": 2,
}


@lru_cache(maxsize=1)
def _goldens():
    return json.loads(GOLDENS.read_text(encoding="utf-8"))


def _cases():
    return _goldens()["cases"]


def _meta():
    return _goldens()["_meta"]


def _lf(raw):
    return raw.replace(b"\r\n", b"\n")


# --- generator hash -------------------------------------------------------------

def test_json_was_produced_by_the_committed_generator():
    """A generator edit without a regeneration, or a regeneration from an older
    generator, leaves the recorded hash behind. The hash is taken over LF line
    endings because a checkout may convert them."""
    have = hashlib.sha256(_lf(GENERATOR.read_bytes())).hexdigest()
    assert _meta()["generator_sha256"] == have, (
        "commons-screen-goldens.json does not match commons-screen-goldens.cjs: "
        "regenerate it (node commons-screen-goldens.cjs --dist <gateway dist/engine> "
        "--source-ref \"<tag and commit>\"); never edit the JSON by hand")


# --- bytes ----------------------------------------------------------------------

def test_json_is_pure_ascii_and_holds_no_credential_shaped_literal():
    raw = GOLDENS.read_bytes()
    assert raw.isascii(), "non-ASCII byte in the goldens: every such character must be a \\uXXXX escape"
    text = raw.decode("ascii")
    for shape in BLOCKED_SHAPES:
        assert re.search(shape, text) is None, f"credential-shaped literal /{shape}/ in the goldens"
    # positive control: the shapes are live, and the escape the generator writes is what defeats them
    assert re.search(BLOCKED_SHAPES[0], "AK" + "IA" + "ZZZZTESTFAKE0000")
    assert re.search(BLOCKED_SHAPES[0], "\\u0041K" + "IA" + "ZZZZTESTFAKE0000") is None


# --- schema and counts ------------------------------------------------------------

def test_schema_and_counts_are_self_consistent():
    meta, cases = _meta(), _cases()
    assert meta["schema"] == 1 and meta["kind"] == "commons-screen-goldens"
    for key in ("source", "runtime", "contract", "residual_table", "secret_detectors_seen", "counts"):
        assert key in meta, f"_meta.{key} missing"
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), "duplicate case id"
    table = meta["residual_table"]
    assert [e["index"] for e in table] == list(range(len(table)))
    assert len(table) == 33 and len({e["kind"] for e in table}) == 24
    n_pass = 0
    by_group = {}
    for c in cases:
        assert CASE_ID.match(c["id"]), c["id"]
        assert set(c["pattern"]) <= PATTERN_KEYS, (c["id"], sorted(set(c["pattern"]) - PATTERN_KEYS))
        expect = c["expect"]
        assert set(expect) == {"pass", "reasons", "text_sha256", "needs_entries"}, c["id"]
        assert re.fullmatch(r"[0-9a-f]{64}", expect["text_sha256"]), c["id"]
        assert expect["pass"] == (expect["reasons"] == []), f"{c['id']}: pass must mean no reasons"
        if expect["pass"]:
            assert expect["needs_entries"] == [], c["id"]
            n_pass += 1
        by_group[c["group"]] = by_group.get(c["group"], 0) + 1
    counts = meta["counts"]
    assert counts["cases"] == len(cases)
    assert counts["pass"] == n_pass and counts["flagged"] == len(cases) - n_pass
    assert counts["by_group"] == by_group
    # both classes are numerous: near-miss passes guard against over-flagging
    assert counts["pass"] >= 100 and counts["flagged"] >= 250


# --- reason shapes and order -------------------------------------------------------

def _kinds_follow_table_order(kinds, table_kinds):
    i = 0
    for kind in kinds:
        while i < len(table_kinds) and table_kinds[i] != kind:
            i += 1
        if i == len(table_kinds):
            return False
        i += 1
    return True


def test_reasons_have_the_two_gate_shapes_in_gate_order():
    table_kinds = [e["kind"] for e in _meta()["residual_table"]]
    saw_both = False
    for c in _cases():
        reasons = c["expect"]["reasons"]
        secret = [r for r in reasons if r.startswith("Secret/")]
        assert len(secret) <= 1, c["id"]
        if secret:
            assert reasons[0] == secret[0], f"{c['id']}: the secret reason comes first"
            assert SECRET_REASON.match(secret[0]), (c["id"], secret[0])
        residual = [r for r in reasons if not r.startswith("Secret/")]
        kinds = []
        for r in residual:
            m = RESIDUAL_REASON.match(r)
            assert m, (c["id"], r)
            assert int(m.group("n")) >= 1, (c["id"], r)
            kinds.append(m.group("kind"))
        assert _kinds_follow_table_order(kinds, table_kinds), f"{c['id']}: residual reasons out of table order {kinds}"
        saw_both = saw_both or bool(secret and residual)
    assert saw_both, "no case carries both a secret and a residual reason"


# --- coverage ----------------------------------------------------------------------

def test_every_residual_entry_is_needed_by_at_least_two_cases():
    meta, cases = _meta(), _cases()
    table = meta["residual_table"]
    needed = [0] * len(table)
    for c in cases:
        needs = c["expect"]["needs_entries"]
        assert needs == sorted(set(needs)), c["id"]
        residual_kinds = {RESIDUAL_REASON.match(r).group("kind")
                          for r in c["expect"]["reasons"] if r.startswith("Residual ")}
        for idx in needs:
            assert 0 <= idx < len(table), (c["id"], idx)
            assert table[idx]["kind"] in residual_kinds, f"{c['id']}: entry {idx} is not behind any reason"
            needed[idx] += 1
    assert needed == meta["counts"]["needing_cases_per_entry"]
    thin = [(i, table[i]["kind"], n) for i, n in enumerate(needed) if n < 2]
    assert not thin, f"table entries needed by fewer than two cases: {thin}"
    reported = {RESIDUAL_REASON.match(r).group("kind")
                for c in cases for r in c["expect"]["reasons"] if r.startswith("Residual ")}
    assert reported == {e["kind"] for e in table}, "a residual kind is never reported"


def test_every_secret_detector_and_base64_depth_is_reached():
    seen = set()
    for c in _cases():
        for r in c["expect"]["reasons"]:
            m = SECRET_REASON.match(r)
            if m:
                seen.update(m.group("names").split(", "))
    assert sorted(seen) == _meta()["secret_detectors_seen"]
    assert TOP_LEVEL_DETECTORS <= seen, sorted(TOP_LEVEL_DETECTORS - seen)
    depths = {name.count("base64-embedded:") for name in seen}
    assert depths == {0, 1, 2, 3}, f"base64 nesting depths reached: {sorted(depths)}"


def test_trap_families_keep_their_size():
    ids = [c["id"] for c in _cases()]
    short = {p: (sum(i.startswith(p) for i in ids), floor)
             for p, floor in FAMILY_FLOORS.items() if sum(i.startswith(p) for i in ids) < floor}
    assert not short, f"family (have, floor): {short}"


# --- independent text assembly -----------------------------------------------------

def _luhn(digits):
    nums = re.sub(r"[^0-9]", "", digits)
    if len(nums) < 13 or len(nums) > 19:
        return False
    total = 0
    for i, d in enumerate(reversed(nums)):
        n = int(d)
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _is_opaque_signature(sig):
    # fullmatch, not match with $: JavaScript $ without the multiline flag
    # matches only at the very end, so a trailing newline makes a signature non-opaque
    if re.fullmatch(r"[0-9a-f]{16}", sig):
        return not (re.fullmatch(r"[0-9]{16}", sig) and _luhn(sig))
    return re.fullmatch(r"[A-Za-z]+(?:[-_][A-Za-z]+)*", sig) is not None


def _joined(value):
    # null and an absent key (undefined in the gate) join as empty text; a number as its decimal text
    if value is None:
        return ""
    assert isinstance(value, (str, int)) and not isinstance(value, bool), value
    return str(value)


def _leakage_text(p):
    parts = ([p.get("context")] + list(p.get("approach") or []) + [p.get("outcome"), p.get("lesson")]
             + list(p.get("tags") or []) + list(p.get("sourceTraceIds") or [])
             + list(p.get("contributorIds") or []))
    parts = [_joined(x) for x in parts]
    signature = _joined(p.get("signature"))
    if signature != "" and not _is_opaque_signature(signature):
        parts.append(signature)
    return unicodedata.normalize("NFKC", "\n".join(parts))


def _utf8_like_the_gate(text):
    # a lone surrogate becomes U+FFFD, as it does when the gate's text is hashed as UTF-8
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").encode("utf-8")


def test_text_hashes_match_an_independent_assembly_of_the_text():
    wrong = [c["id"] for c in _cases()
             if hashlib.sha256(_utf8_like_the_gate(_leakage_text(c["pattern"]))).hexdigest()
             != c["expect"]["text_sha256"]]
    assert not wrong, f"{len(wrong)} case(s) assemble to a different text: {wrong[:10]}"


# --- regeneration ------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("node") or not os.environ.get("COMMONS_GATEWAY_DIST"),
                    reason="needs node and COMMONS_GATEWAY_DIST (the gateway's compiled dist/engine directory)")
def test_regeneration_against_the_real_gate_reproduces_the_committed_json():
    """The strongest check there is: run the real compiled gate over the corpus
    again and compare every byte except the recorded machine runtime."""
    proc = subprocess.run(["node", str(GENERATOR), "--dist", os.environ["COMMONS_GATEWAY_DIST"], "--check"],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
