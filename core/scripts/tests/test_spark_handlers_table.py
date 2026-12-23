"""aspirations-spark reads each question's handler from its own file (LLM-reduction item 26).

The handlers moved out of the skill so a spark pass loads only the ones whose question
fired. The cost of that move is a pointer that can rot: a renamed file, or a handler
added back inline, and the skill either reads nothing or loads everything again. This
pins both directions: every file the Question handlers table names exists, and every
handler file is named by the table, once. The one handler no question fires is the
Program-Alignment Response's (LLM-reduction item 366): the skill names it in that step,
where boost-sparks-consume.sh says to read it, and that names it too.

It also pins that no question handler writes `sparks_generated` itself (LLM-reduction
item 391): spark-record.sh --fired already counts every fired question, so a handler's
own increment counted it twice and inflated yield_rate for exactly the questions that
have handlers.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
HANDLERS = ROOT / "core" / "config" / "spark-handlers"
TABLE_HEAD = "#### Question handlers: read only the ones whose question fired"
ROW = re.compile(r"^\| (sq-[^|]+) \| [^|]+ \| `(core/config/spark-handlers/[^`]+)` \|$", re.M)
BOOST_HEAD = "### Program-Alignment Response (boost_generative_sparks consumer)"
BOOST_HANDLER = "core/config/spark-handlers/program-alignment-boost.md"


def table_rows(text):
    assert text.count(TABLE_HEAD) == 1, "the Question handlers table is missing or doubled"
    section = text[text.index(TABLE_HEAD):]
    section = section[: section.index("\n### ")]
    return ROW.findall(section)


def test_every_named_file_exists_and_every_file_is_named():
    rows = table_rows(SKILL.read_text(encoding="utf-8"))
    named = [path for _, path in rows] + [BOOST_HANDLER]
    assert len(named) == len(set(named)), "a handler file is named twice"
    for path in named:
        assert (ROOT / path).is_file(), f"the table names {path}, which does not exist"
    on_disk = sorted(f"core/config/spark-handlers/{p.name}" for p in HANDLERS.glob("*.md"))
    assert sorted(named) == on_disk


def test_each_file_holds_the_handler_for_its_first_question():
    for ids, path in table_rows(SKILL.read_text(encoding="utf-8")):
        first = ids.split(",")[0].strip()
        assert first in (ROOT / path).read_text(encoding="utf-8"), f"{path} never names {first}"


def test_no_handler_is_back_inline():
    text = SKILL.read_text(encoding="utf-8")
    inline = [h for h in re.findall(r"^#### (.+)$", text, re.M) if "Spark" in h or "sq-0" in h]
    assert inline == [], f"handler(s) back in the skill: {inline}"


def test_check_can_fail():
    """Positive control: a row pointing at a missing file, or an extra file, is caught."""
    text = SKILL.read_text(encoding="utf-8").replace("spark-handlers/sq-018.md", "spark-handlers/sq-018x.md")
    named = [p for _, p in table_rows(text)]
    assert not all((ROOT / p).is_file() for p in named)
    assert not re.findall(r"^#### (.+Spark.*)$", "#### Work Discovery Spark Handler", re.M) == []


def test_boost_handler_is_named_by_its_step_and_by_the_consumer():
    text = SKILL.read_text(encoding="utf-8")
    assert text.count(BOOST_HEAD) == 1
    step = text[text.index(BOOST_HEAD):]
    step = step[: step.index("\n### ", 1)]
    assert "boost-sparks-consume.sh" in step and BOOST_HANDLER in step
    consumer = (ROOT / "core" / "scripts" / "boost-sparks-consume.py").read_text(encoding="utf-8")
    assert '"%s"' % BOOST_HANDLER in consumer
    assert "sq-007" in (ROOT / BOOST_HANDLER).read_text(encoding="utf-8")


# A handler's own increment, as a literal call or as an instruction. "do NOT increment
# sparks_generated" (sq-018's skip lines) is not one. The boost handler asks sq-007
# outside the question loop, so no spark-record call covers it: it keeps its own pair
# (test_boost_sparks_consume.py pins that).
INCREMENT = re.compile(r"spark-questions-increment\.sh\b[^#|;&]*\bsparks_generated"
                       r"|(?<!not )increment `?sparks_generated", re.I)


def increments_in(directory):
    hits = []
    for p in sorted(directory.glob("*.md")):
        if p.name == Path(BOOST_HANDLER).name:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if INCREMENT.search(line):
                hits.append(f"{p.name}:{n}: {line.strip()}")
    return hits


def test_no_handler_increments_sparks_generated():
    hits = increments_in(HANDLERS)
    assert hits == [], "count the question in spark-record's --fired instead: " + "; ".join(hits)


def test_increment_check_can_fail(tmp_path):
    """Positive control: each pre-item-391 form is caught; the kept forms are not."""
    bad = ["5. Bash: spark-questions-increment.sh sq-018 sparks_generated",
           "10. Increment `sparks_generated` on the spark question",
           "   Skip to step 4 — increment sparks_generated but DO NOT edit Self",
           "6. Bash: spark-questions-increment.sh sq-018 times_asked sq-018 sparks_generated"]
    for i, line in enumerate(bad):
        (tmp_path / f"sq-90{i}.md").write_text(f"# h\n{line}\n", encoding="utf-8")
    (tmp_path / "sq-910.md").write_text(
        "   and leave sq-018 out of `--fired` (do NOT increment sparks_generated)\n"
        "5. Count sq-018 as fired (spark-record's `--fired`)\n", encoding="utf-8")
    (tmp_path / Path(BOOST_HANDLER).name).write_text(
        "    Bash: spark-questions-increment.sh sq-007 sparks_generated\n", encoding="utf-8")
    hits = increments_in(tmp_path)
    assert [h.split(":")[0] for h in hits] == ["sq-900.md", "sq-901.md", "sq-902.md", "sq-903.md"], hits
