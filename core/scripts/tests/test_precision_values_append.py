"""Tests for precision-values-append.py. Temporary node files only; no live tree."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pva", HERE.parent / "precision-values-append.py")
pva = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pva)

NODE = """---
title: x
last_updated: '2026-01-01'
last_update_trigger:
  session: old-sid
---

# X

## Key Insights

- something

## Verified Values

- **Retry cap**: `3` attempts — deploy wrapper

## Related

- y
"""


def node(tmp_path, text=NODE, name="n.md"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def run(p, items, **kw):
    lines = []
    rc, counts = pva.append(p, items, sid=kw.pop("sid", ""), out=lines.append, **kw)
    return rc, counts, lines


def test_line_format_matches_the_convention():
    assert pva.format_value({"label": "Timeout", "value": "30", "unit": "s", "context": "health probe"}) \
        == "- **Timeout**: `30` s — health probe"
    assert pva.format_value({"label": "Path", "value": "core/x.py"}) == "- **Path**: `core/x.py`"
    assert pva.format_value({"label": "Cmd", "value": "a `b`"}) == "- **Cmd**: `` a `b` ``"
    assert pva.format_value({"label": "", "value": "1"}) is None


def test_appends_inside_the_existing_section_and_audits(tmp_path):
    p = node(tmp_path)
    rc, c, lines = run(p, [{"label": "Timeout", "value": "30", "unit": "s", "context": "probe"}])
    text = p.read_text()
    assert rc == 0 and c["appended"] == 1 and c["missing"] == 0
    vv = text.index("## Verified Values")
    assert vv < text.index("- **Timeout**: `30` s — probe") < text.index("## Related")
    assert lines[-1] == "verified_values_count=2 appended=1 present=0 missing_after_write=0"


def test_same_label_and_value_is_present_not_duplicated(tmp_path):
    p = node(tmp_path)
    rc, c, lines = run(p, [{"label": "Retry cap", "value": "3", "unit": "tries", "context": "other"},
                           {"label": "Retry cap", "value": "30"}])
    assert c["present"] == 1 and c["appended"] == 1
    assert p.read_text().count("- **Retry cap**: `3`") == 1
    assert "- **Retry cap**: `30`" in p.read_text()


def test_creates_the_section_when_missing(tmp_path):
    p = node(tmp_path, "# Y\n\nprose\n")
    rc, c, _ = run(p, [{"label": "Port", "value": "8443"}])
    assert rc == 0 and p.read_text().endswith("## Verified Values\n\n- **Port**: `8443`\n\n")


def test_two_identical_items_in_one_call_append_once(tmp_path):
    p = node(tmp_path)
    run(p, [{"label": "Port", "value": "8443"}, {"label": "Port", "value": "8443"}])
    assert p.read_text().count("- **Port**: `8443`") == 1


def test_session_stamp_is_refreshed_on_write(tmp_path):
    p = node(tmp_path)
    run(p, [{"label": "Port", "value": "8443"}], sid="new-sid")
    assert "session: new-sid" in p.read_text() and "old-sid" not in p.read_text()


def test_dry_run_writes_nothing(tmp_path):
    p = node(tmp_path)
    rc, c, lines = run(p, [{"label": "Port", "value": "8443"}], dry_run=True)
    assert rc == 0 and p.read_text() == NODE and "dry_run=1" in lines[-1]


def test_crlf_nodes_keep_their_line_endings(tmp_path):
    p = tmp_path / "c.md"
    p.write_bytes(NODE.replace("\n", "\r\n").encode())
    run(p, [{"label": "Port", "value": "8443"}])
    raw = p.read_bytes()
    assert b"- **Port**: `8443`\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")


def test_main_handles_empty_and_bad_input(tmp_path, capsys):
    p = node(tmp_path)
    assert pva.main(["--node-path", str(p)], stdin="") == 0
    assert "no_values_passed" in capsys.readouterr().out
    assert pva.main(["--node-path", str(p)], stdin="[]") == 0
    assert pva.main(["--node-path", str(p)], stdin="{nope") == 1
    assert pva.main(["--node-path", str(tmp_path / "missing.md")], stdin='[{"label":"a","value":"1"}]') == 1


def test_a_value_from_a_page_of_the_past_is_written_as_reported(tmp_path):
    """ outcome 5: the kind and source say how a value is known. A
    value carried over from a page of the past is [reported] with its locator,
    never [measured]; a measured one names its instrument."""
    p = node(tmp_path)
    rc, c, _ = run(p, [
        {"label": "Latency", "value": "77", "unit": "s", "context": "startup",
         "kind": "measured", "source": "ServerLifecycle.jsonl 2026-12-24 STARTED"},
        {"label": "Boot time", "value": "60", "unit": "s",
         "kind": "reported", "source": "world/audit-reports/g-374-1669/RESULT.md"},
    ])
    text = p.read_text()
    assert rc == 0 and c["appended"] == 2
    assert "- **Latency**: `77` s — startup [measured] — ServerLifecycle.jsonl 2026-12-24 STARTED" in text
    assert "- **Boot time**: `60` s [reported] — world/audit-reports/g-374-1669/RESULT.md" in text
    # The reported line never claims measurement.
    assert "[measured]" not in text.split("- **Boot time**")[1]


def test_kind_without_source_carries_bare_tag(tmp_path):
    p = node(tmp_path)
    assert pva.format_value({"label": "Port", "value": "8443", "kind": "convention"}) \
        == "- **Port**: `8443` [convention]"


def test_unknown_kind_is_refused_and_writes_nothing(tmp_path):
    p = node(tmp_path)
    rc, c, lines = run(p, [{"label": "Port", "value": "8443", "kind": "guessed"}])
    assert rc == 1 and c["appended"] == 0
    assert any("bad kind" in x for x in lines)
    assert p.read_text() == NODE  # nothing written


def test_no_kind_carries_no_tag(tmp_path):
    p = node(tmp_path)
    rc, c, _ = run(p, [{"label": "Port", "value": "8443"}])
    assert rc == 0 and "- **Port**: `8443`" in p.read_text() and "[" not in p.read_text().split("## Verified Values")[1].split("##")[0]
