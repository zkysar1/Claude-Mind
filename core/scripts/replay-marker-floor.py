#!/usr/bin/env python3
"""Size-matched permutation floor for a /replay Step 3 marker, in one call.

/replay Step 3 ("Cross-Hypothesis Pattern Mining") lists a method that must
run in order before any batch-discovered marker is believed: derive the marker
from `title`, de-circularize (drop the batch from both arms), compute the
noise floor by permutation at the marker's OWN group size, report the
exceedance probability and the median, and run the controls in the same call
(the date-free `id[11:]` checksum, a common-word title split, and the
date-only `id[:10]` checksum). The skill says `/compare-batch-vs-corpus-rate`
does not supply that floor and told the model to "build the floor yourself",
so every run hand-wrote the same statistics. This script is that method.

Population. The corpus is the deduped union of `pipeline-read.sh --stage
resolved` and `--stage archived` (both daemon-only), resolved first, so a
record present in both keeps its live copy. Only records whose `outcome` is
CONFIRMED or CORRECTED are scored; the rest are counted and left out.

Marker. A case-insensitive regular expression matched against `title` by
default. `--fields` may add `position` and `claim` (the skill's next choices)
and nothing else: the resolution narrative is written after and about the
outcome, so a marker read from it measures the outcome itself (guard-4758).
Any other field is refused with exit 2.

Steps, in the skill's order:
  1. Drop the batch ids from the corpus (both arms). A marker with no members
     left is a pure selection artifact (verdict SELECTION-ARTIFACT).
  2. delta = CORRECTED rate inside the marker group minus outside, in points.
  3. Shuffle: `--permutations` random groups of the marker's own size (seeded,
     so a rerun reproduces the numbers); exceedance = share of them with
     |delta| at least the marker's, plus their median and 95th percentile.
  4. Controls on the same corpus: the parity of sum(ord) over `id[11:]` (date
     removed), over `id[:10]` (date only), and a size-matched common-word
     split: the title word (3+ letters, not itself a marker match) whose
     record count is closest to the marker's group size.
  5. Verdict: ABOVE-FLOOR when exceedance is 5% or less, else NOTHING
     (`below_median` says when the marker was not even close). ABOVE-FLOOR
     clears this floor only; the outcome control in
     `/compare-batch-vs-corpus-rate` and the date and category checks still
     apply.

Output (`--json`, else readable text). Exits 0 when the floor ran, 2 on an
unreadable store or a refused argument.
"""

import argparse
import json
import random
import re
import statistics
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STAGES = ("resolved", "archived")
POSITIVE, NEGATIVE = "CORRECTED", "CONFIRMED"
ALLOWED_FIELDS = ("title", "position", "claim")
WORD = re.compile(r"[a-z][a-z0-9]{2,}")
EXCEEDANCE_BAR = 0.05


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd(stage):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/pipeline-read.sh", "--stage", stage)


def read_corpus(run=default_run):
    """(records, error). Resolved first, then archived; first copy of an id wins."""
    seen, out = set(), []
    for s in STAGES:
        rc, raw, err = run(_read_cmd(s))
        if rc != 0:
            why = (err or raw or "").strip().splitlines()
            return None, "pipeline-read.sh --stage %s rc=%s %s" % (s, rc, why[-1] if why else "")
        try:
            data = json.loads(raw or "")
        except ValueError:
            return None, "pipeline-read.sh --stage %s output is not JSON" % s
        if not isinstance(data, list):
            return None, "pipeline-read.sh --stage %s did not return a list" % s
        for r in data:
            if isinstance(r, dict) and r.get("id") not in seen:
                seen.add(r.get("id"))
                out.append(r)
    return out, None


def _checksum_even(text):
    return sum(ord(c) for c in text) % 2 == 0


def _delta(flags, ys):
    """CORRECTED rate inside the flagged group minus outside, in points; None if a side is empty."""
    n_in = sum(flags)
    n_out = len(flags) - n_in
    if n_in == 0 or n_out == 0:
        return None
    pos_in = sum(y for f, y in zip(flags, ys) if f)
    return round(100.0 * (pos_in / n_in - (sum(ys) - pos_in) / n_out), 2)


def _size_matched_word(corpus, n, rx):
    """The title word whose record count is closest to n (ties: more common, then a-z)."""
    df = {}
    for r in corpus:
        for w in set(WORD.findall((r.get("title") or "").lower())):
            df[w] = df.get(w, 0) + 1
    words = [w for w in df if not rx.search(w)]
    if not words:
        return None
    return min(words, key=lambda w: (abs(df[w] - n), -df[w], w))


def floor(records, pattern, fields=("title",), batch_ids=(), permutations=2000, seed=0):
    rx = re.compile(pattern, re.IGNORECASE)
    scored = [r for r in records if r.get("outcome") in (POSITIVE, NEGATIVE)]
    batch = set(batch_ids)
    corpus = [r for r in scored if r.get("id") not in batch]

    def hit(r):
        return any(isinstance(r.get(f), str) and rx.search(r[f]) for f in fields)

    flags = [bool(hit(r)) for r in corpus]
    ys = [1 if r.get("outcome") == POSITIVE else 0 for r in corpus]
    n = sum(flags)
    rep = {
        "status": "ok",
        "marker": {"regex": pattern, "fields": list(fields)},
        "records_read": len(records),
        "not_scored": len(records) - len(scored),
        "batch_removed": len(scored) - len(corpus),
        "batch_hits_removed": sum(1 for r in scored if r.get("id") in batch and hit(r)),
        "corpus": len(corpus),
        "base_rate": round(100.0 * sum(ys) / len(ys), 2) if ys else None,
        "group_n": n,
        "group_rate": round(100.0 * sum(y for f, y in zip(flags, ys) if f) / n, 2) if n else None,
        "delta_pp": _delta(flags, ys),
    }
    if n == 0:
        rep["verdict"] = "SELECTION-ARTIFACT"
        return rep
    if rep["delta_pp"] is None:
        rep["verdict"] = "INSUFFICIENT-DATA"
        return rep
    rng = random.Random(seed)
    idx = list(range(len(corpus)))
    total, n_out = sum(ys), len(corpus) - n
    perm = []
    for _ in range(permutations):
        pos_in = sum(ys[i] for i in rng.sample(idx, n))
        perm.append(abs(100.0 * (pos_in / n - (total - pos_in) / n_out)))
    perm.sort()
    word = _size_matched_word(corpus, n, rx)
    word_flags = [word in set(WORD.findall((r.get("title") or "").lower())) for r in corpus] if word else []
    d = abs(rep["delta_pp"])
    exceed = sum(1 for p in perm if p >= d - 1e-9) / len(perm)
    rep.update({
        "permutations": permutations,
        "seed": seed,
        "exceedance": round(exceed, 4),
        "perm_median_pp": round(statistics.median(perm), 2),
        "perm_p95_pp": round(perm[min(len(perm) - 1, int(0.95 * len(perm)))], 2),
        "below_median": d < statistics.median(perm),
        "controls": {
            "id_without_date": _delta([_checksum_even(str(r.get("id", ""))[11:]) for r in corpus], ys),
            "id_date_only": _delta([_checksum_even(str(r.get("id", ""))[:10]) for r in corpus], ys),
        },
        "common_word": {"word": word, "n": sum(word_flags),
                        "delta_pp": _delta(word_flags, ys) if word else None},
        "verdict": "ABOVE-FLOOR" if exceed <= EXCEEDANCE_BAR else "NOTHING",
    })
    return rep


def render(r):
    if r["status"] != "ok":
        return "replay-marker-floor: %s (%s)" % (r["status"], r.get("error", ""))
    lines = ["replay-marker-floor: %s" % r["verdict"],
             "marker /%s/ on %s: %s of %s corpus records, CORRECTED %s%% vs base %s%%, "
             "delta %s pp" % (r["marker"]["regex"], ",".join(r["marker"]["fields"]), r["group_n"],
                              r["corpus"], r["group_rate"], r["base_rate"], r["delta_pp"]),
             "batch removed: %s records (%s marker hits); not scored: %s" % (
                 r["batch_removed"], r["batch_hits_removed"], r["not_scored"])]
    if "exceedance" in r:
        lines.append("floor at n=%s: exceedance %.1f%%, median %s pp, p95 %s pp%s (%s permutations, seed %s)"
                     % (r["group_n"], 100 * r["exceedance"], r["perm_median_pp"], r["perm_p95_pp"],
                        ", below the median" if r["below_median"] else "", r["permutations"], r["seed"]))
        c, w = r["controls"], r["common_word"]
        lines.append("controls: id[11:] %s pp, id[:10] %s pp, title word %r (n=%s) %s pp" % (
            c["id_without_date"], c["id_date_only"], w["word"], w["n"], w["delta_pp"]))
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--regex", required=True, help="marker, matched case-insensitively")
    ap.add_argument("--fields", default="title", help="comma list from: title, position, claim")
    ap.add_argument("--batch", default="", help="comma-separated batch record ids to drop")
    ap.add_argument("--permutations", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    fields = tuple(f.strip() for f in a.fields.split(",") if f.strip())
    bad = [f for f in fields if f not in ALLOWED_FIELDS]
    try:
        re.compile(a.regex)
    except re.error as e:
        bad.append("--regex: %s" % e)
    if bad or not fields or a.permutations < 1:
        r = {"status": "refused",
             "error": "marker fields must come from %s (guard-4758: never the resolution "
                      "narrative); got %s" % (", ".join(ALLOWED_FIELDS), bad or "none")}
    else:
        records, err = read_corpus(run=run)
        if err:
            r = {"status": "unreadable", "error": err}
        else:
            batch = [b.strip() for b in a.batch.split(",") if b.strip()]
            r = floor(records, a.regex, fields, batch, a.permutations, a.seed)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0 if r["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
