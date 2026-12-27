"""The text of a working-memory file, written at libyaml's speed (the twin of _yaml_load).

Every writer of working-memory.yaml goes through dump_text, so all of them write one layout.
On a 5.3 MB file the pure-Python emitter took 9.45 s and libyaml 0.71 s (2026-12-25), and the
file's lock counts as abandoned after 10 s: a slower write lets a second writer in.

libyaml breaks and quotes long texts in other places than the pure emitter, so the bytes
differ and the data does not. Read the file as YAML, never by its lines.
"""
from __future__ import annotations

import sys

import yaml

_STYLE = {"default_flow_style": False, "sort_keys": False}
_said = set()


def _say(why):
    """Once per process and reason: the slow write is what lets the lock run out."""
    if why not in _said:
        _said.add(why)
        print("[yaml] %s: working memory is written with the slow emitter, about 13 times slower" % why, file=sys.stderr)


def dump_text(data) -> str:
    """``data`` as YAML text. Only what the readers can load is written; anything else raises.

    The pure emitter takes over where libyaml cannot write: a lone surrogate, which it
    escapes and _yaml_load.safe_load reads back, and a PyYAML built without libyaml.
    """
    fast = getattr(yaml, "CSafeDumper", None)
    if fast is not None:
        try:
            return yaml.dump(data, Dumper=fast, allow_unicode=True, **_STYLE)
        except UnicodeEncodeError:
            _say("a text holds half a character pair, which libyaml refuses")
    else:
        _say("this PyYAML has no libyaml")
    # Escaped: the pure emitter writes U+0085 as a line break, which reads back as a space.
    return yaml.dump(data, Dumper=yaml.SafeDumper, **_STYLE)
