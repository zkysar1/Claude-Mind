"""The text of a working-memory file, written at libyaml's speed (the twin of _yaml_load).

Every writer of working-memory.yaml goes through dump_text, so all of them write one layout.
On a 5.3 MB file the pure-Python emitter took 9.45 s and libyaml 0.71 s (2026-12-25), and the
file's lock counts as abandoned after 10 s: a slower write lets a second writer in.

libyaml breaks and quotes long texts in other places than the pure emitter, so the bytes
differ and the data does not. Read the file as YAML, never by its lines.
"""
from __future__ import annotations

import re
import sys

import yaml

from _yaml_load import _STAND_IN, _STAND_IN_ESCAPE

_STYLE = {"default_flow_style": False, "sort_keys": False}
_HALF = re.compile("[\ud800-\udfff]")
_said = set()


def _say(why):
    """Once per process and reason: the slow write is what lets the lock run out."""
    if why not in _said:
        _said.add(why)
        print("[yaml] %s: working memory is written with the slow emitter, about 13 times slower" % why, file=sys.stderr)


class _HalfPairDumper(getattr(yaml, "CSafeDumper", yaml.SafeDumper)):
    """libyaml's emitter for data that holds half a character pair, which it refuses: \\uDxxx goes
    in as \\U0010Dxxx, as _yaml_load reads it."""

    def _text(self, value):
        if _STAND_IN.search(value) or _STAND_IN_ESCAPE.search(value):
            raise UnicodeError("the data already holds a stand-in")
        swapped = _HALF.sub(lambda m: chr(ord(m[0]) + 0x100000), value)
        return self.represent_scalar("tag:yaml.org,2002:str", swapped, style=None if swapped == value else '"')


_HalfPairDumper.add_representer(str, _HalfPairDumper._text)


def dump_text(data) -> str:
    """``data`` as YAML text. Only what the readers can load is written; anything else raises.

    Half a character pair, which libyaml refuses, is written as its escape (_HalfPairDumper),
    and _yaml_load.safe_load reads it back. The pure emitter takes over where that cannot
    work, and in a PyYAML built without libyaml.
    """
    fast = getattr(yaml, "CSafeDumper", None)
    if fast is not None:
        try:
            return yaml.dump(data, Dumper=fast, allow_unicode=True, **_STYLE)
        except UnicodeEncodeError:
            pass
        try:
            text = yaml.dump(data, Dumper=_HalfPairDumper, allow_unicode=True, **_STYLE)
            return _STAND_IN_ESCAPE.sub(r"\\u\1", text)  # libyaml writes the stand-in as this escape
        except UnicodeError:
            _say("a text holds half a character pair and also its stand-in")
    else:
        _say("this PyYAML has no libyaml")
    # Escaped: the pure emitter writes U+0085 as a line break, which reads back as a space.
    return yaml.dump(data, Dumper=yaml.SafeDumper, **_STYLE)
