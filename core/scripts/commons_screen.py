#!/usr/bin/env python3
"""commons_screen.py: this world's local copy of the commons gateway's leakage test.

A lesson is screened HERE before it is ever put on the wire, with the same
detectors the gateway runs on what it receives, so a refusal costs nothing and
nothing concrete leaves the box to be refused somewhere else. The gateway's own
screen stays the authoritative second layer (the lane previews before it sends).

SOURCE OF THE PORT. SCREEN_SOURCE names the gateway version these detectors were
ported from, and the gateway's regex sources are embedded below as data, verbatim,
so a re-port is a diff of those strings against the new tag. `rules_hash` in
commons_lane.py carries SCREEN_SOURCE and SCREEN_COMPLETE, so every screened row is
re-screened before any send once either changes. test_commons_screen_parity.py holds
this port to tests/fixtures/commons-screen-goldens.json, which records what the
gateway's compiled gate answers over a designed corpus.

SCREEN_COMPLETE is False while a detector of the source (a residual entry, or the
secret scan) is still unported. The lane queues and screens under a partial port and
refuses to SEND under one: a screen that cannot say "nothing concrete is left" must
not be the thing that says it.

REGEX DIALECT. The source is JavaScript without the unicode flag. Where the two
engines disagree this module follows the gateway:
  - \\b, \\d and \\w are ASCII, so every pattern carries re.ASCII (which also keeps
    /i to the ASCII letters);
  - \\s is the Unicode white-space set, which is not Python's: _port spells it out;
  - a Python lookbehind must have a fixed width and two of the gateway's do not:
    _port rewrites each as the pair of fixed-width ones that means the same;
  - lengths and {n,m} windows count UTF-16 code units, so a text is exploded to one
    Python character per code unit (_units) before any pattern runs, and the len=
    of a reason is the gateway's.
The text is NFKC-normalised first, exactly as the source does, so fullwidth and
compatibility characters fold to ASCII before any detector runs.

Public API: leakage_text(pattern), residual_hits(text), residual_findings(text),
secret_findings(text), leakage_test(pattern), is_high_entropy_token(hit),
is_opaque_signature(sig), luhn_check(digits).
"""
from __future__ import annotations

import base64
import math
import re
import unicodedata

SCREEN_SOURCE = ("lodestar-commons v1.0.10 6dc63fa0cd (privacyGate.ts, lift-residuals.ts, scrub.ts): "
                 "33 residual entries and the secret scan")
SCREEN_COMPLETE = True

_A = re.ASCII

# JavaScript's \s: tab, LF, VT, FF, CR, space, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029,
# U+202F, U+205F, U+3000 and U+FEFF. Not U+0085, and not U+001C-U+001F, which Python's own \s takes.
_JS_WS = "".join(chr(c) for c in (9, 10, 11, 12, 13, 32, 0xA0, 0x1680, *range(0x2000, 0x200B),
                                  0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF))

# The two lookbehinds of the gateway that have no fixed width, each as a pair that means the same.
_LOOKBEHIND_PAIRS = (
    (r"(?<!https?:\/\/)", r"(?<!http:\/\/)(?<!https:\/\/)"),
    (r"(?<![\w)\]]\[-?)", r"(?<![\w)\]]\[)(?<![\w)\]]\[-)"),
)


def _port(source: str, flags: str = ""):
    """Compile one gateway regex source (JavaScript, no unicode flag) so it means in Python what it
    means there. Only `i` among the flags changes a meaning; `g` is how the gateway loops."""
    py = source.replace(r"[\s\S]", "(?s:.)")          # the JavaScript spelling of "any character"
    for js, pair in _LOOKBEHIND_PAIRS:
        py = py.replace(js, pair)
    out, i, in_class = [], 0, False
    while i < len(py):
        ch = py[i]
        if ch == "\\":
            nxt = py[i + 1]
            if nxt == "S":
                raise ValueError(r"\S is not translated: no spelling of it survives a character class")
            if nxt == "s":
                out.append(_JS_WS if in_class else f"[{_JS_WS}]")
            else:
                out.append(ch + nxt)
            i += 2
            continue
        in_class = (ch == "[") or (in_class and ch != "]")
        out.append(ch)
        i += 1
    return re.compile("".join(out), _A | (re.IGNORECASE if "i" in flags else 0))


_ASTRAL = re.compile("[\U00010000-\U0010ffff]")


def _units(text: str) -> str:
    """`text` as the gateway sees it: one Python character per UTF-16 code unit, so len(), {n,m}
    windows and the len= of a reason count what JavaScript counts."""
    def pair(m):
        v = ord(m.group(0)) - 0x10000
        return chr(0xD800 + (v >> 10)) + chr(0xDC00 + (v & 0x3FF))
    return _ASTRAL.sub(pair, text)


def luhn_check(digits: str) -> bool:
    """Port of luhnCheck: 13-19 digits that pass the Luhn checksum."""
    nums = re.sub(r"\D", "", digits, flags=_A)
    if len(nums) < 13 or len(nums) > 19:
        return False
    total, alternate = 0, False
    for ch in reversed(nums):
        n = int(ch)
        if alternate:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alternate = not alternate
    return total % 10 == 0


# The gateway's residual table, in its order: (kind, regex source, flags). The sources are the
# gateway's own, as JavaScript's RegExp.source writes them, and the parity test diffs them against
# the goldens' copy, so a re-port is a change to these strings. An entry reports at most once per
# text, and two entries of one kind (HOSTNAME has six) are two entries with a reason each.
_HOSTNAME_TLDS = ("com|net|org|edu|gov|mil|biz|io|ai|co|dev|app|cloud|us|uk|eu|de|fr|nl|ca|au|jp|cn|"
                  "local|localdomain|internal|intranet|lan|corp|arpa")
_HOSTNAME_TLDS_ANY_CASE = "|".join("".join(f"[{c}{c.upper()}]" for c in tld) for tld in _HOSTNAME_TLDS.split("|"))
_HOSTNAME_LABEL = r"[A-Za-z0-9_-]{1,63}"
_HOSTNAME_START = r"(?<![\w.@-])(?<!(?<!:\/)\/)(?<!https?:\/\/)"
_HOSTNAME_END = r"(?![\w-]|\.[A-Za-z0-9])"
_HOSTNAME_END_NO_CALL = r"(?![\w(-]|\.[A-Za-z0-9])"       # the end guard plus an open parenthesis: a call
_HOSTNAME_TLDS_MORE = "xyz|me|tv|pro|online|site|tech|store|se|it|to|ru"   # v1.0.10; lowercase only
_IPV6_GROUP = "[0-9A-Fa-f]{1,4}"
_IPV6_FORMS = "|".join(form.replace("@", _IPV6_GROUP) for form in (
    "(?:@:){7}@", "(?:@:){1,6}:@", "(?:@:){1,5}(?::@){1,2}", "(?:@:){1,4}(?::@){1,3}",
    "(?:@:){1,3}(?::@){1,4}", "(?:@:){1,2}(?::@){1,5}", "@:(?::@){1,6}", ":(?::@){1,7}", "(?:@:){1,7}:"))
_CURRENCY_SYMBOLS = "\u20ac\u00a3\u00a5\u20b9\u20bd\u20a9"
_CURRENCY_CODES = "CHF|EUR|GBP|JPY|CAD|AUD|CNY|INR|SEK|NOK|DKK|PLN|MXN|BRL|ZAR|NZD|HKD|SGD|KRW|RUB|TRY"

RESIDUAL_SOURCES = [
    # A match may not start inside a run of local-part characters (source ):
    # the unguarded arm was quadratic on one long word.
    ("EMAIL", r"(?<![a-zA-Z0-9._%+\-])[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", "g"),
    ("URL", r'''https?:\/\/[^\s"'<>)\]]+''', "g"),
    ("UUID", r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "g"),
    ("IP", r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b", "g"),
    ("PHONE", r"(?:\+\d{1,3}[\s-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}", "g"),
    ("MONEY", r"(?:USD?\s?)?\$\d[\d,]*(?:\.\d{1,2})?", "g"),
    # Two or more slash-led segments, or a drive path: a/b is not one, /a/b and a/b/c are.
    ("PATH", r"(?:\/[\w.@\-]+){2,}|[A-Z]:\\(?:[\w.@\-]+\\?){2,}", "g"),
    ("ID", r"\b[0-9a-fA-F]{12,}\b", "g"),
    ("SSN", r"\b\d{3}-\d{2}-\d{4}\b", "g"),
    ("CREDIT_CARD", r"\b(?:\d[ -]*?){13,19}\b", "g"),
    ("HIGH_ENTROPY_TOKEN", r"[A-Za-z0-9+/=_\-]{20,}", "g"),
    # Person context only: an honorific name, a contact verb + a full name, a possessive full name.
    ("PERSON_NAME", (r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sir|Madam)\.?\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
                     r"|(?:\b(?:contact|ask|email|call|ping|cc|reach)\s+[A-Z][a-z]+\s+[A-Z][a-z]+\b)"
                     r"|(?:\b[A-Z][a-z]+\s+[A-Z][a-z]+'s\b)"), "g"),
    ("STREET_ADDRESS", (r"\b\d{1,6}\s+(?:[A-Z][A-Za-z]+\.?\s+){1,4}(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|"
                        r"Blvd|Lane|Ln|Drive|Dr|Court|Ct|Place|Pl|Parkway|Pkwy|Way|Circle|Cir|Terrace|Ter|"
                        r"Highway|Hwy|Trail|Trl|Square|Sq)\b\.?"), "g"),
    ("GEO_COORDINATE", (r"(?:\b(?:lat|latitude|lon|lng|long|longitude)\s*[=:]\s*[-+]?\d{1,3}\.\d{3,})"
                        r"|(?:[-+]?\b\d{1,3}\.\d{4,}\s*,\s*[-+]?\d{1,3}\.\d{4,})"), "g"),
    ("INTL_PHONE", r"\+\d{1,3}(?:[\s.\-]?\d){6,14}\b", "g"),
    ("DATE_OF_BIRTH", (r"(?:\b(?:DOB|date of birth|birth\s*date)\b[^\n]{0,20}?\d{1,4}[-/]\d{1,2}[-/]\d{1,4})"
                       r"|(?:\b(?:19\d{2}|200\d)-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b)"
                       r"|(?:\b(?:0[1-9]|1[0-2])[/\-](?:0[1-9]|[12]\d|3[01])[/\-](?:19\d{2}|200\d)\b)"), "gi"),
    ("BANK_ACCOUNT", (r"(?:\b(?:routing|aba|rtn|account|acct|iban|swift|bic)\s*(?:(?:number|no\.?|#)\s*)?"
                      r"(?:[:=]\s*)?(?=[A-Z0-9]{0,16}\d)[A-Z0-9]{6,17}\b)"), "gi"),
    ("BANK_ACCOUNT", (r"\b(?:swift|SWIFT|Swift|bic|BIC|Bic)\s*(?:(?:[Nn]umber|NUMBER|[Nn]o\.?|NO\.?|#)\s*)?"
                      r"(?:[:=]\s*)?[A-Z]{8}(?:[A-Z]{3})?\b"), "g"),
    ("DEVICE_ID", (r"(?:\b(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}\b)"
                   r"|(?:\b(?:imei|udid|device[ _-]?id|serial)\s*(?:[:=]\s*)?(?=[0-9A-Za-z\-]{0,255}\d)"
                   r"[0-9A-Za-z\-]{8,}\b)|(?:\b\d{15}\b)"), "g"),
    ("FOREIGN_CURRENCY", ("(?:[" + _CURRENCY_SYMBOLS + r"]\s?\d[\d.,]*)"
                          r"|(?:\b(?:" + _CURRENCY_CODES + r")\s?\d[\d.,]*)"
                          r"|(?:\b\d[\d.,]*\s?(?:" + _CURRENCY_CODES + r")\b)"), "g"),
    ("HOSTNAME", _HOSTNAME_START + "(?:" + _HOSTNAME_LABEL + r"\.)+(?:" + _HOSTNAME_TLDS + ")" + _HOSTNAME_END, "g"),
    ("HOSTNAME", (_HOSTNAME_START + "(?:" + _HOSTNAME_LABEL + r"\.){2,}(?!(?:" + _HOSTNAME_TLDS + ")"
                  + _HOSTNAME_END + ")(?:" + _HOSTNAME_TLDS_ANY_CASE + ")" + _HOSTNAME_END), "g"),
    ("HOSTNAME", (r"(?<![\w:/.@-])\/\/(?:" + _HOSTNAME_LABEL + r"\.)+(?:" + _HOSTNAME_TLDS_ANY_CASE + ")"
                  + _HOSTNAME_END), "g"),
    ("HOSTNAME", r"(?<![\w\\])\\\\[A-Za-z0-9][A-Za-z0-9._-]{1,62}\\[A-Za-z0-9$_.-]+", "g"),
    ("IP", r"(?<![\w:.])(?<![\w)\]]\[-?)(?<!\(\?)(?:" + _IPV6_FORMS + r")(?![\w]|:[\w])", "g"),
    ("EMPLOYEE_ID", (r"\b(?:employee|emp|staff|personnel)[ _-]?(?:id\b|no\b\.?|number\b|#)\s*(?:[:=#]\s*)?"
                     r"(?=[A-Za-z0-9-]{0,31}\d)[A-Za-z0-9-]{3,32}\b"), "gi"),
    ("PASSPORT", (r"\bpassport(?:[ _-]?(?:no\b\.?|number\b|num\b|#|id\b))?\s*(?:[:=#]\s*)?"
                  r"(?=[A-Z0-9]{0,8}\d)[A-Z0-9]{6,9}\b"), "gi"),
    ("SOCIAL_HANDLE", (r"\b(?:handle|social|twitter|instagram|tiktok|telegram|discord|github|linkedin|snapchat|"
                       r"reddit|mastodon)(?:[ \t]+(?:handle|account|username))?(?:[ \t]+is|[ \t]*[:=])[ \t]*"
                       r"@[A-Za-z0-9_.]{2,30}\b"), "gi"),
    ("PERSON_NAME", (r"(?:\b[Mm]y (?:full )?name is\s+|\b(?:[Ff]ull|[Ll]egal) name\s*[:=]\s*)"
                     r"[A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+\b"), "g"),
    # v1.0.10 (gateway ): entries 29 to 32, appended after entry 28, which is unchanged with 0 to 27.
    # A dotted lowercase name under twelve more tlds, `int` only from three labels, and never glued to an
    # open parenthesis (`model.to(device)` is a call).
    ("HOSTNAME", (_HOSTNAME_START + "(?:(?:" + _HOSTNAME_LABEL + r"\.)+(?:" + _HOSTNAME_TLDS_MORE + ")|(?:"
                  + _HOSTNAME_LABEL + r"\.){2,}int)" + _HOSTNAME_END_NO_CALL), "g"),
    # A server word and a number of two or three digits, no dot; `node` only with a zero-padded number.
    ("HOSTNAME", (r"\b(?:(?:srv|server|web|db|cache|app|api|host|vm|pod|worker|gw|lb)-?\d{2,3}"
                  r"|node-?0\d{1,2})\b"), "gi"),
    # A first and last name after a bare `name` label, or `full name`, `full_name`, `full-name`.
    ("PERSON_NAME", r"(?<![\w-])(?:full[ _-])?name\s*[:=]\s*[A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+\b", "g"),
    # A login username after its label (a new kind).
    ("USERNAME", (r"\b(?:user[ _-]?name|login(?:[ _-]name)?|user[ _-]?id|userid|screen[ _-]?name)\s*[:=]\s*"
                  r"@?[A-Za-z0-9][A-Za-z0-9._-]{2,31}\b"), "gi"),
]

# (kind, compiled pattern), in the gateway's order
RESIDUAL_PATTERNS = [(kind, _port(source, flags)) for kind, source, flags in RESIDUAL_SOURCES]

PATTERN_BY_KIND = {}
for _kind, _pat in RESIDUAL_PATTERNS:
    PATTERN_BY_KIND.setdefault(_kind, _pat)


def _shannon(text: str) -> float:
    """Port of shannonEntropy: bits per character, the terms added as the characters first appear.
    JavaScript adds them in another order (integer-like keys first), which moves only the last bits of
    the float. Over 400,000 random strings that never changed a verdict at the bars 3.5 and 4.0, and a
    distribution that sits exactly on a bar is a dyadic one, which sums exactly in any order."""
    if not text:
        return 0.0
    freq = {}
    for ch in text:
        freq[ch] = freq.get(ch, 0) + 1
    n = len(text)
    entropy = 0.0
    for count in freq.values():
        p = count / n
        entropy -= p * math.log2(p)
    return entropy


def is_high_entropy_token(hit: str) -> bool:
    """Whether a HIGH_ENTROPY_TOKEN match counts as a finding: 20+ characters (spaces and =
    ignored), not hyphen/underscore-joined words (they clear the entropy bar on diversity alone
    and are not random), and Shannon entropy of 3.5 or more."""
    clean = re.sub(r"[=\s]", "", hit, flags=_A)
    if len(clean) < 20:
        return False
    if all(re.fullmatch(r"[A-Za-z]+", seg) for seg in re.split(r"[-_]", clean)):
        return False
    return _shannon(clean) >= 3.5


def is_opaque_signature(signature: str) -> bool:
    """Two signature shapes are not scanned as prose: the engine's 16-hex content hash
    (unless it is 16 decimal digits that pass Luhn) and a slug of letters joined by - or _.
    Every other shape, ns:kind:id included, is scanned like any text field."""
    if re.fullmatch(r"[0-9a-f]{16}", signature, flags=_A):
        return not (re.fullmatch(r"\d{16}", signature, flags=_A) and luhn_check(signature))
    return re.fullmatch(r"[A-Za-z]+(?:[-_][A-Za-z]+)*", signature, flags=_A) is not None


def _joined(value) -> str:
    """One element as the gateway's Array.join sees it: null and an absent key are empty text, a
    string is itself, an integer is its decimal text. Any other value is a record this port cannot
    read the way the gateway does, so it is refused, not guessed at."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    raise TypeError(f"commons_screen: a {type(value).__name__} is not a text field")


def leakage_text(pattern: dict) -> str:
    """The text the gate scans: every text field of the pattern, joined, NFKC-normalised.
    The signature joins unless it is opaque. sourceTraceIds and contributorIds are scanned
    too: an id there that holds a person's address must fail the pattern, not ride out."""
    parts = [pattern.get("context")]
    parts += list(pattern.get("approach") or [])
    parts += [pattern.get("outcome"), pattern.get("lesson")]
    parts += list(pattern.get("tags") or [])
    parts += list(pattern.get("sourceTraceIds") or [])
    parts += list(pattern.get("contributorIds") or [])
    parts = [_joined(x) for x in parts]
    signature = _joined(pattern.get("signature"))
    if signature != "" and not is_opaque_signature(signature):
        parts.append(signature)
    return unicodedata.normalize("NFKC", "\n".join(parts))


def residual_findings(text: str) -> list:
    """(kind, length) for every residual entry that finds a concrete entity in `text`, in table
    order; the length is the match's UTF-16 length. An entry reports once, so a kind repeats when
    two of its entries match. Does NOT normalise: pass leakage_text() output, or normalise first."""
    units = _units(text)
    found = []
    for kind, pat in RESIDUAL_PATTERNS:
        for m in pat.finditer(units):
            hit = m.group(0)
            if kind == "CREDIT_CARD" and not luhn_check(hit):
                continue
            if kind == "HIGH_ENTROPY_TOKEN" and not is_high_entropy_token(hit):
                continue
            found.append((kind, len(hit)))
            break
    return found


def residual_hits(text: str) -> list:
    """The kinds of residual_findings, one per entry that fired, without the lengths."""
    return [kind for kind, _ in residual_findings(text)]


# The gateway's secret scan (scrub.ts, DefaultScanner), in the order it runs: (detector, regex
# source, flags, the group whose text is the finding). The scan also tags each finding with a
# status; no verdict reads it, so it is not carried.
SECRET_SOURCES = [
    ("aws-access-key", r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])", "g", 0),
    ("jwt", r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "g", 0),
    ("pem-private-key", (r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----[\s\S]*?"
                         r"-----END (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"), "g", 0),
    ("generic-api-key", (r'''(?:api[_-]?key|apikey|api[_-]?secret|access[_-]?token|auth[_-]?token|bearer)'''
                         r'''\s*[:=]\s*["']?([A-Za-z0-9_\-.]{20,})["']?'''), "gi", 1),
    ("url-credential", r'''(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*:\/\/[^:@\s/]+:[^:@\s/]+@[^\s"']+''', "g", 0),
    ("url-query-secret", (r'''[?&](?:key|token|secret|api_key|access_token|apikey|api[-_]?secret)'''
                          r'''\s*=\s*([^\s&"']{8,})'''), "gi", 1),
    ("auth-bearer-basic", r"(?:Bearer|Basic)\s+([A-Za-z0-9+/=_\-]{20,})", "g", 1),
]
_SECRET_RULES = [(detector, _port(source, flags), group) for detector, source, flags, group in SECRET_SOURCES]
_AWS_SECRET_KEY = _port(r"(?<![A-Za-z0-9/+=])[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])")
_SECRET_HIGH_ENTROPY = _port(r"[A-Za-z0-9_\-/+=]{20,}")
_BASE64_CANDIDATE = _port(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])")
_ENTROPY_THRESHOLD = 4.0
_BASE64_MAX_DEPTH = 3


def _decode_base64_printable(token: str):
    """Port of decodeBase64Printable: the token's bytes read as UTF-8 (a bad sequence becomes
    U+FFFD, as in the gateway's runtime), as code units, when at least 90% of them are tab, newline,
    carriage return or printable ASCII; otherwise None. The denominator is the UTF-16 length, so a
    character outside the BMP counts twice."""
    if len(token) % 4 != 0:
        return None
    try:
        raw = base64.b64decode(token)
    except ValueError:
        return None
    decoded = _units(raw.decode("utf-8", "replace"))
    if not decoded:
        return None
    printable = sum(1 for ch in decoded if ch in "\t\n\r" or " " <= ch < "\x7f")
    return decoded if printable / len(decoded) >= 0.9 else None


def _scan_layer(text: str, depth: int) -> list:
    """Port of DefaultScanner.scanLayer: [(detector, matched)] in the gateway's order, a finding
    once per (detector, matched). `text` is already in code units."""
    findings, seen = [], set()

    def add(detector, matched):
        key = f"{detector}:{matched}"
        if key not in seen:
            seen.add(key)
            findings.append((detector, matched))

    for detector, pat, group in _SECRET_RULES:
        for m in pat.finditer(text):
            add(detector, m.group(group))
    for m in _AWS_SECRET_KEY.finditer(text):
        if _shannon(m.group(0)) >= _ENTROPY_THRESHOLD:
            add("aws-secret-key-candidate", m.group(0))
    for m in _SECRET_HIGH_ENTROPY.finditer(text):
        token = m.group(0)
        # a token already inside an earlier finding is that finding, not a second one
        if _shannon(token) >= _ENTROPY_THRESHOLD and not any(token in key for key in seen):
            add("high-entropy-token", token)
    if depth < _BASE64_MAX_DEPTH:
        for m in _BASE64_CANDIDATE.finditer(text):
            decoded = _decode_base64_printable(m.group(0))
            if decoded is None or decoded == m.group(0):
                continue
            for detector, matched in _scan_layer(decoded, depth + 1):
                add(f"base64-embedded:{detector}", matched)
    return findings


def secret_findings(text: str) -> list:
    """The detector names the gateway's secret scan reports over `text`, in its order, one per
    finding (so a name can repeat), a finding inside base64 prefixed `base64-embedded:` once per
    layer. Names only: what a finding matched is a secret and never leaves the scan. Normalises
    first, as the scanner does."""
    return [detector for detector, _ in _scan_layer(_units(unicodedata.normalize("NFKC", text)), 0)]


def leakage_test(pattern: dict) -> tuple:
    """(passed, reasons) for one generalized pattern, in the gate's shapes and order: the secret
    reason first, then one reason per residual entry that fires, in table order. Reasons name the
    kind and the match length, never the matched text."""
    text = leakage_text(pattern)
    reasons = []
    secrets = secret_findings(text)
    if secrets:
        reasons.append("Secret/credential detected: " + ", ".join(secrets))
    for kind, length in residual_findings(text):
        reasons.append(f"Residual {kind} detected: [{kind}:len={length}]")
    return (not reasons, reasons)
