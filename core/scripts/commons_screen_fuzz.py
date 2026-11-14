#!/usr/bin/env python3
"""commons_screen_fuzz.py: differential fuzz of commons_screen.py against the gateway's compiled gate.

WHAT IT MEASURES. The golden file holds a designed corpus. This tool adds volume: it generates patterns from a
seed, runs the REAL compiled gate over them (tests/fixtures/commons-screen-fuzz.cjs, one node call per batch)
and this port over the same patterns, and compares (pass, reasons) exactly, reasons in order. Run it at every
re-port of the screen (core/config/conventions/commons-contribution.md, "The local screen is measured"):

  python3 core/scripts/commons_screen_fuzz.py --dist <gateway dist/engine> --work-dir <scratch dir> --seed 1 --count 110000
  python3 core/scripts/commons_screen_fuzz.py --dist <gateway dist/engine> --work-dir <scratch dir> --sabotage all

HOW THE PATTERNS ARE MADE. Templates for every detector family (a row per shape: the shapes the screen exists to
catch) are filled from small generators, then mutated at the places the two regex engines can part: one character
replaced, inserted or deleted, ASCII case flipped, a delimiter or a word character glued on, a span turned
fullwidth (NFKC folds it back), spaces swapped for exotic white space. The fragments sit in random fields of the
pattern. Every character the mutator may add is first normalised by the gateway's runtime and by this Python's
unicodedata, and kept only when they agree: the two differ on a few dozen code points (a known limit of the port,
core/config/conventions/commons-contribution.md), and the fuzz is not the place to rediscover them.

WHAT IT REPORTS. The differences (the first --show in full), how often each reason family occurred in the gate's
answers (a family seen fewer than MIN_PER_FAMILY times is not measured, and the run says so), and how often each
residual-table entry matched in the first --reach-sample patterns. Exit 0: no difference and every family
measured. 1: a difference. 2: the run could not measure (a family unseen, a node failure).

THE COMPARISON IS SHOWN ABLE TO SEE A FAULT. --sabotage applies one in-memory change to the port and expects at
least one difference: a dropped entry, an always-true Luhn check, UTF-16 unit counting off, the hostname boundary
of the v1.0.10 entry, entropy plus 0.02. A sabotage that produces no difference means the generator never reaches
what that change breaks, and the run exits 2.
"""
from __future__ import annotations

import argparse
import base64
import collections
import json
import random
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import commons_screen as screen  # noqa: E402

NODE_HALF = SCRIPTS / "tests" / "fixtures" / "commons-screen-fuzz.cjs"
MIN_PER_FAMILY = 25
NODE_TIMEOUT_S = 900

LOWER = "abcdefghijklmnopqrstuvwxyz"
UPPER = LOWER.upper()
DIGITS = "0123456789"
HEX = "0123456789abcdefABCDEF"
B64 = LOWER + UPPER + DIGITS + "+/"
TOKEN = LOWER + UPPER + DIGITS + "+/=_-"
USERNAME_CHARS = LOWER + UPPER + DIGITS + "._-"
PUNCT = " \t:=@.-_()[]{}/\\,;#+$%&*'\"<>!?~^|"
WORDS = ("the build job ran on a shared worker and logged a retry before the cache was warm so the next step "
         "reused it while the queue stayed short and each lesson kept its context small").split()
FIRST = "Jane John Maria Ahmed Wei Olga Carlos Priya Chen Setup Test".split()
LAST = "Smith Public Doe Roe Garcia Khan Nguyen Silva Node Runner".split()
LABELS = "db host api srv web app cdn mail files build example acme corp internal node shop x".split()
# typed here, not read from the port: a tld the port forgot must still be generated
TLDS = ("com net org edu gov mil biz io ai co dev app cloud us uk eu de fr nl ca au jp cn local localdomain "
        "internal intranet lan corp arpa xyz me tv pro online site tech store int se it to ru info in id is es "
        "ch md py js rs sh txt").split()
SERVER_WORDS = "srv server web db cache app api host vm pod worker gw lb node".split()
USER_LABELS = ["username", "user name", "user_name", "user-name", "login", "login name", "login_name",
               "login-name", "userid", "user id", "user_id", "user-id", "screen name", "screen_name", "screen-name"]
NAME_LABELS = ["name", "full name", "full_name", "full-name", "Full name", "legal name", "Legal Name",
               "my name is", "My full name is", "her name is", "named", "Name", "username"]
OTHER_LABELS = ["employee id", "emp no.", "staff #", "personnel number", "passport", "passport no", "twitter",
                "github handle is", "instagram account", "device id", "serial", "imei", "account number",
                "routing", "iban", "swift", "lat", "longitude", "DOB", "date of birth"]
CURRENCIES = "CHF EUR GBP JPY CAD AUD CNY INR SEK NOK DKK PLN MXN BRL ZAR NZD HKD SGD KRW RUB TRY".split()
SEPARATORS = [": ", ":", " = ", "=", " : ", ":  ", " ", " is ", "\t=\t"]
EXOTIC_WS = ["\u00a0", "\u1680", "\u2000", "\u2003", "\u200a", "\u2028", "\u2029", "\u202f", "\u205f", "\u3000",
             "\ufeff", "\u0085", "\u001c", "\u001f", "\u200b", "\u180e", "\v", "\f", "\r"]

# A row per shape. {name} is a slot, filled by Gen.
TEMPLATES = [
    "{local}@{host}", "{w}.{w}+{d2}@{host}", "mail {local}@{host} now",
    "{scheme}://{host}/{w}/{w}", "{scheme}://{host}", "see {scheme}://{host}/{w}?q={w}) ok",
    "{h8}-{h4}-{h4}-{h4}-{h12}", "{ip4}", "host {ip4}:{n}", "{ip6}", "[{ip6}]", "ip[{ip6}]", "{ip6} and {w}",
    "({d3}) {d3}-{d4}", "{d3}-{d3}-{d4}", "{d3}.{d3}.{d4}", "+{d1} {d3} {d3} {d4}", "+{d2}{d9}", "+{d2} {d2} {d4} {d4}",
    "${n}", "$ {n}", "USD ${n}.{d2}", "US${n},{d3}",
    "/{w}/{w}", "/{w}", "{w}/{w}/{w}", "C:\\{w}\\{w}", "../{w}/{w}",
    "{hex}", "id={hex}", "{hex}-{w}", "{d3}-{d2}-{d4}", "{card}", "card {card} ok",
    "{tok}", "key {tok}", "{w}-{w}-{w}-{w}-{w}", "{w}_{w}_{w}_{w}",
    "ask Dr. {FN} {LN}", "contact {FN} {LN}", "{FN} {LN}'s notes", "my name is {pname}", "{nlabel}{sep}{pname}",
    "{nlabel}{sep}{pname} {olabel}{sep}{alnum}", "{n} {W} {W} {suffix}", "{n} {W} {suffix}.",
    "lat{sep}{d2}.{d5}", "{d2}.{d5}, -{d2}.{d5}", "DOB{sep}{d4}-{d2}-{d2}", "{d4}-{d2}-{d2}", "{d2}/{d2}/{d4}",
    "date of birth {d1}/{d2}/{d2}", "{olabel}{sep}{d9}", "iban DE{d2}{d8}{d10}", "SWIFT {upper8}", "swift{sep}{upper8}{d1}",
    "{mac}", "imei{sep}{d15}", "serial {hex}", "{d15}", "\u20ac{n}.{d2}", "{cc} {n}", "{n} {cc}", "{cc}{n}",
    "{host}", "{label}.{label}.{tld}", "{label}.{tld}", "//{host}/{w}", "\\\\{w}\\{w}", "\\\\{w}\\{w}$",
    "{sw}{d1}", "{sw}-{d2}", "{sw}{d3}", "{sw}{d4}", "node{d2}", "node-0{d1}", "NODE0{d2}", "{W}-{sw}-{d2}",
    "{label}.{tld}({w})", "{host} ({w})", "{label}.{label}.{tld}.", "{host}:{n}", "call {label}.{tld}(x)",
    "{olabel}{sep}{alnum}", "twitter{sep}@{uname}", "employee id{sep}{alnum}", "passport{sep}{alnum9}",
    "{ulabel}{sep}{uname}", "{ulabel}{sep}@{uname}", "{ulabel}{sep}{pname}", "{ulabel}{sep}{uname} {nlabel}{sep}{pname}",
    "{aws}", "{jwt}", "{pemb} {b64} {peme}", "api_key{sep}{tok}", "password={w}", "{scheme}://{w}:{w}@{host}/x",
    "?token={tok}", "&key={tok}", "Bearer {b64}", "Basic {b64}", "{wrapped}", "{wrapped} and {w}",
    "{w} {w} {w}", "{W} {W}", "{w}, {w}; {w}.",
]
SLOT = re.compile(r"\{(\w+)\}")


def candidate_chars() -> list:
    """Characters worth putting into a pattern, before the two runtimes vote on them."""
    chars = list(PUNCT) + EXOTIC_WS
    chars += list("\u00e9\u00fc\u00f1\u0131\u0130\u017f\u212a\u00df\ufb01\u00b2\u00b9\u00bd\u2163\u338f\u2121\u01c6")
    chars += [chr(c) for c in range(0xFF01, 0xFF5F)]                     # fullwidth ASCII
    chars += [chr(c) for c in range(0x1CCD6, 0x1CCFA)]                   # outlined letters and digits (Unicode 16): the known limit
    chars += ["\U0001f600", "\U0001d400", "\U0001d7cf", "\U0001f1e6", "\u0301", "\u200d", "\u200c",
              "\ud800", "\udc00", "\x00", "\x7f", "\x1b"]
    return chars


class Gen:
    def __init__(self, seed: int, pool: list):
        self.r = random.Random(seed)
        self.pool = pool
        self.pool_set = set(pool)
        s = self.slots = {
            "w": lambda: self.pick(WORDS), "W": lambda: self.pick(WORDS).capitalize(),
            "FN": lambda: self.pick(FIRST), "LN": lambda: self.pick(LAST),
            "n": lambda: self.run(DIGITS, 1, 6), "local": lambda: self.run(LOWER + DIGITS + "._%+-", 1, 12),
            "host": self.host, "label": lambda: self.pick(LABELS), "tld": lambda: self.pick(TLDS),
            "sw": lambda: self.case(self.pick(SERVER_WORDS)), "scheme": lambda: self.pick(["http", "https", "ftp", "file"]),
            "ip4": self.ip4, "ip6": self.ip6, "mac": self.mac, "card": self.card, "hex": lambda: self.run(HEX, 8, 24),
            "tok": lambda: self.run(TOKEN, 14, 44), "b64": lambda: self.run(B64, 20, 60), "suffix": self.suffix,
            "pname": self.pname, "uname": self.uname, "sep": self.sep, "alnum": lambda: self.run(UPPER + DIGITS, 4, 12),
            "alnum9": lambda: self.run(UPPER + DIGITS, 6, 9), "upper8": lambda: self.run(UPPER, 8, 8),
            "nlabel": lambda: self.pick(NAME_LABELS), "ulabel": lambda: self.case(self.pick(USER_LABELS)),
            "olabel": lambda: self.pick(OTHER_LABELS), "cc": lambda: self.pick(CURRENCIES),
            "aws": self.aws, "jwt": self.jwt, "pemb": lambda: self.pem("BEGIN"), "peme": lambda: self.pem("END"),
            "wrapped": self.wrapped,
        }
        for k in range(1, 16):
            s[f"d{k}"] = lambda k=k: self.run(DIGITS, k, k)
        for k in (4, 8, 12):
            s[f"h{k}"] = lambda k=k: self.run(HEX, k, k)

    # --- small generators -----------------------------------------------------------------
    def pick(self, seq):
        return seq[self.r.randrange(len(seq))]

    def chance(self, p: float) -> bool:
        return self.r.random() < p

    def run(self, alphabet: str, lo: int, hi: int) -> str:
        return "".join(self.r.choice(alphabet) for _ in range(self.r.randint(lo, hi)))

    def case(self, s: str) -> str:
        k = self.r.randrange(4)
        return s.upper() if k == 0 else (s.capitalize() if k == 1 else (self.flip(s) if k == 2 else s))

    def flip(self, s: str) -> str:
        return "".join(c.swapcase() if c.isascii() and self.chance(0.3) else c for c in s)

    def host(self) -> str:
        h = ".".join(self.pick(LABELS) + (self.run(DIGITS, 0, 2) if self.chance(0.3) else "") for _ in range(self.r.randint(1, 4)))
        tld = self.pick(TLDS)
        return f"{h}.{tld.upper() if self.chance(0.1) else tld}"

    def ip4(self) -> str:
        return ".".join(str(self.pick((self.r.randint(0, 255), self.r.randint(0, 300), "0" + str(self.r.randint(0, 99))))) for _ in range(4))

    def ip6(self) -> str:
        groups = [self.run(HEX, 1, 4) for _ in range(self.r.randint(1, 8))]
        if len(groups) < 8 and self.chance(0.8):                  # fewer than eight groups: one `::` somewhere
            at = self.r.randint(0, len(groups))
            return ":".join(groups[:at]) + "::" + ":".join(groups[at:])
        return ":".join(groups)

    def mac(self) -> str:
        return self.pick((":", "-")).join(self.run(HEX, 2, 2) for _ in range(6))

    def card(self) -> str:
        digits = [self.r.randint(0, 9) for _ in range(self.r.randint(12, 19))]
        if self.chance(0.6):                                  # a Luhn-valid number: fix the check digit
            body, total = digits[:-1], 0
            for i, d in enumerate(reversed(body)):
                d = d * 2 if i % 2 == 0 else d
                total += d - 9 if d > 9 else d
            digits[-1] = (10 - total % 10) % 10
        text = "".join(map(str, digits))
        sep = self.pick(("", " ", "-", " -"))
        return sep.join(text[i:i + 4] for i in range(0, len(text), 4)) if sep else text

    def suffix(self) -> str:
        return self.pick("Street St Avenue Ave Road Rd Boulevard Blvd Lane Ln Drive Dr Court Ct Place Pl Parkway Way Circle Terrace Highway Trail Square".split())

    def pname(self) -> str:
        mid = (" " + self.pick(UPPER) + self.pick((".", ""))) if self.chance(0.3) else ""
        return f"{self.pick(FIRST)}{mid} {self.pick(LAST)}"

    def uname(self) -> str:
        n = self.pick((1, 2, 3, 3, 8, 12, 31, 32, 33, 40))
        return self.pick(USERNAME_CHARS if self.chance(0.7) else LOWER) + "".join(self.r.choice(USERNAME_CHARS) for _ in range(n - 1))

    def sep(self) -> str:
        return self.pick(SEPARATORS) if self.chance(0.9) else self.pick(EXOTIC_WS) + self.pick(SEPARATORS)

    def aws(self) -> str:
        return "AK" + "IA" + self.run(UPPER + DIGITS, 16, 16)

    def jwt(self) -> str:
        return ".".join("eyJ" + self.run(B64.replace("+", "").replace("/", "") + "-_", 12, 30) if i < 2 else self.run(B64, 12, 30) for i in range(3))

    def pem(self, word: str) -> str:
        return "-" * 5 + word + " " + self.pick(("", "RSA ", "EC ", "OPENSSH ")) + "PRIVATE " + "KEY" + "-" * 5

    def wrapped(self) -> str:
        inner = self.pick((self.aws, self.jwt, lambda: "api_key=" + self.run(TOKEN, 20, 30), lambda: self.run(TOKEN, 24, 40)))()
        for _ in range(self.r.randint(1, 4)):
            inner = base64.b64encode(inner.encode("utf-8")).decode("ascii")
        return inner

    # --- text, mutation, pattern ------------------------------------------------------------
    def fill(self, template: str) -> str:
        return SLOT.sub(lambda m: self.slots[m.group(1)](), template)

    def mutate(self, s: str) -> str:
        for _ in range(self.r.randint(1, 3)):
            if not s:
                break
            i, k = self.r.randrange(len(s)), self.r.randrange(8)
            if k == 0:
                s = s[:i] + self.pick(self.pool) + s[i + 1:]
            elif k == 1:
                s = s[:i] + self.pick(self.pool) + s[i:]
            elif k == 2:
                s = s[:i] + s[i + 1:]
            elif k == 3:
                s = self.flip(s)
            elif k == 4:
                s = self.pick("([\"'</-_.@:=\\") + s + self.pick(("", ")", "]", "\"", "'", ">", "/", "-", "_", ".", ":", "(", "x", "1"))
            elif k == 5:
                j = min(len(s), i + self.r.randint(1, 12))
                s = s[:i] + "".join(self.fullwidth(c) for c in s[i:j]) + s[j:]
            elif k == 6:
                s = s.replace(" ", self.pick(EXOTIC_WS), self.r.randint(1, 3))
            else:
                s = self.pick(("x", "7", "\u00e9", "-", "_", ".")) + s
        return s

    def fullwidth(self, c: str) -> str:
        wide = chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c
        return wide if wide in self.pool_set or wide == c else c

    def text(self) -> str:
        pieces = []
        for _ in range(self.r.randint(1, 4)):
            piece = self.fill(self.pick(TEMPLATES))
            if self.chance(0.5):
                piece = self.mutate(piece)
            if self.chance(0.003):
                piece = (piece + " ") * self.r.randint(50, 300)
            pieces.append(piece)
            if self.chance(0.6):
                pieces.append(" ".join(self.pick(WORDS) for _ in range(self.r.randint(1, 6))))
        return self.pick((" ", " ", " ", "\n", ", ", "; ", self.pick(EXOTIC_WS))).join(pieces)

    def signature(self) -> str:
        k = self.r.randrange(7)
        return ("", "", self.run("0123456789abcdef", 16, 16), self.run(DIGITS, 16, 16), "-".join(self.pick(WORDS) for _ in range(3)),
                "ns:kind:" + self.fill("{hex}"), "-".join(self.pick(WORDS) for _ in range(2)) + "\n")[k]

    def entry(self):
        k = self.r.randrange(30)
        return None if k == 0 else (self.r.randint(0, 99999) if k == 1 else self.text())

    def pattern(self) -> dict:
        p = {"context": "", "approach": [], "outcome": "", "lesson": "", "tags": [], "signature": self.signature(), "sourceTraceIds": []}
        if self.chance(0.4):
            p["contributorIds"] = []
        lists = [k for k in ("approach", "tags", "sourceTraceIds", "contributorIds") if k in p]
        for _ in range(self.r.randint(1, 4)):
            if self.chance(0.5):
                key = self.pick(("context", "outcome", "lesson"))
                p[key] = (p[key] + "\n" if p[key] else "") + self.text()
            else:
                p[self.pick(lists)].append(self.entry())
        return p


# --- the node half, the pool and the comparison ----------------------------------------------

def run_node(dist: str, work: Path, name: str, lines: list, mode: str = "leakage") -> list:
    source, answers = work / f"{name}-in.jsonl", work / f"{name}-out.jsonl"
    source.write_text("\n".join(lines) + "\n", encoding="ascii")
    proc = subprocess.run(["node", str(NODE_HALF), "--dist", dist, "--in", str(source), "--out", str(answers), "--mode", mode],
                          capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
    if proc.returncode != 0:
        raise RuntimeError(f"node half failed (rc={proc.returncode}): {proc.stderr[-600:]}")
    # nfkc answers hold raw characters (U+2028 and U+0085 among them): split on the newline only, never splitlines()
    return [json.loads(line) for line in answers.read_text(encoding="utf-8").split("\n") if line != ""]


def agreed_pool(dist: str, work: Path) -> tuple:
    """(characters both runtimes normalise alike, the ones they do not)."""
    chars = candidate_chars()
    answers = run_node(dist, work, "pool", [json.dumps(c) for c in chars], "nfkc")
    keep = [c for c, a in zip(chars, answers) if unicodedata.normalize("NFKC", c) == a]
    return keep, [c for c in chars if c not in keep]


def family_of(reason: str) -> str:
    m = re.match(r"Residual (\S+) detected", reason)
    return m.group(1) if m else "SECRET"


def differences(patterns: list, gate: list) -> list:
    """(index, port answer, gate answer) for every pattern the two answer differently."""
    out = []
    for i, (p, g) in enumerate(zip(patterns, gate)):
        ok, reasons = screen.leakage_test(p)
        if (ok, reasons) != (bool(g[0]), list(g[1])):
            out.append((i, (ok, reasons), (bool(g[0]), list(g[1]))))
    return out


SABOTAGES = ["drop-entry:0", "drop-entry:29", "drop-entry:30", "drop-entry:31", "drop-entry:32",
             "luhn-always", "utf16-off", "hostname-boundary", "entropy-plus"]


def sabotage(name: str):
    """Apply one in-memory change to the port; returns the function that undoes it."""
    if name.startswith("drop-entry:"):
        saved, n = screen.RESIDUAL_PATTERNS, int(name.split(":")[1])
        screen.RESIDUAL_PATTERNS = [e for i, e in enumerate(saved) if i != n]
        return lambda: setattr(screen, "RESIDUAL_PATTERNS", saved)
    if name == "luhn-always":
        saved = screen.luhn_check
        screen.luhn_check = lambda digits: True
        return lambda: setattr(screen, "luhn_check", saved)
    if name == "utf16-off":
        saved = screen._units
        screen._units = lambda text: text
        return lambda: setattr(screen, "_units", saved)
    if name == "hostname-boundary":
        saved, (kind, source, flags) = screen.RESIDUAL_PATTERNS, screen.RESIDUAL_SOURCES[29]
        loosened = source.replace(r"(?![\w(-]", r"(?![\w-]")
        assert loosened != source, "the sabotage no longer finds the guard it removes"
        screen.RESIDUAL_PATTERNS = [(kind, screen._port(loosened, flags)) if i == 29 else e for i, e in enumerate(saved)]
        return lambda: setattr(screen, "RESIDUAL_PATTERNS", saved)
    if name == "entropy-plus":
        saved = screen._shannon
        screen._shannon = lambda text: saved(text) + 0.02
        return lambda: setattr(screen, "_shannon", saved)
    raise ValueError(f"unknown sabotage {name!r}; known: {SABOTAGES}")


def measure(dist: str, work: Path, seed: int, count: int, batch: int, pool: list, reach_sample: int = 0) -> dict:
    families, found, reach = collections.Counter(), [], collections.Counter()
    done, started = 0, time.perf_counter()
    for b in range((count + batch - 1) // batch):
        gen = Gen(seed * 1_000_003 + b, pool)
        patterns = [gen.pattern() for _ in range(min(batch, count - done))]
        gate = run_node(dist, work, "batch", [json.dumps(p) for p in patterns])
        for _, reasons in gate:
            for r in reasons:
                families[family_of(r)] += 1
        for d in differences(patterns, gate):
            found.append((done + d[0], patterns[d[0]], d[1], d[2]))
        for p in patterns[:max(0, reach_sample - done)]:
            units = screen._units(screen.leakage_text(p))
            for i, (_, pat) in enumerate(screen.RESIDUAL_PATTERNS):
                if pat.search(units):
                    reach[i] += 1
        done += len(patterns)
    return {"patterns": done, "families": families, "differences": found, "reach": reach,
            "seconds": round(time.perf_counter() - started, 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dist", required=True, help="the gateway's compiled dist/engine directory")
    ap.add_argument("--work-dir", required=True, help="a scratch directory for the batch files")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--count", type=int, default=110000)
    ap.add_argument("--batch", type=int, default=55000)
    ap.add_argument("--show", type=int, default=5)
    ap.add_argument("--reach-sample", type=int, default=20000)
    ap.add_argument("--sabotage", help="a sabotage name, or 'all' to try each in turn")
    ap.add_argument("--sabotage-count", type=int, default=20000, help="patterns per sabotage")
    args = ap.parse_args(argv)
    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    try:
        pool, dropped = agreed_pool(args.dist, work)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        print(f"CANNOT MEASURE: {e}")
        return 2
    print(f"pool: {len(pool)} characters agreed by both runtimes, {len(dropped)} left out "
          f"({' '.join('U+%04X' % ord(c) for c in dropped)})")

    if args.sabotage:
        names = SABOTAGES if args.sabotage == "all" else [args.sabotage]
        silent = []
        for name in names:
            undo = sabotage(name)
            try:
                result = measure(args.dist, work, args.seed, args.sabotage_count, args.batch, pool)
            finally:
                undo()
            n = len(result["differences"])
            print(f"sabotage {name:<20} differences: {n}")
            if n == 0:
                silent.append(name)
        if silent:
            print(f"UNSEEN: the comparison saw nothing for {silent}; the generator does not reach what they break")
            return 2
        return 0

    result = measure(args.dist, work, args.seed, args.count, args.batch, pool, args.reach_sample)
    kinds = sorted({k for k, _ in screen.RESIDUAL_PATTERNS}) + ["SECRET"]
    print(f"seed {args.seed}: {result['patterns']} patterns in {result['seconds']} s; "
          f"{len(screen.RESIDUAL_PATTERNS)} residual entries, {len(kinds)} reason families")
    print("families: " + " ".join(f"{k}={result['families'][k]}" for k in kinds))
    print(f"reach (entries matching, first {args.reach_sample} patterns): "
          + " ".join(f"{i}={result['reach'][i]}" for i in range(len(screen.RESIDUAL_PATTERNS))))
    found = result["differences"]
    print(f"differences: {len(found)}")
    for index, pattern, port, gate in found[:args.show]:
        print(f"  pattern {index}: {json.dumps(pattern)[:600]}\n    port: {port}\n    gate: {gate}")
    if found:
        return 1
    thin = [k for k in kinds if result["families"][k] < MIN_PER_FAMILY]
    if thin:
        print(f"NOT MEASURED: fewer than {MIN_PER_FAMILY} answers for {thin}")
        return 2
    print("OK: no difference, every family measured")
    return 0


if __name__ == "__main__":
    sys.exit(main())
