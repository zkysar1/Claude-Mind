"""Release-owned pytest defaults ().

pytest.ini is a deployment-local file: an install keeps a deployment's own copy whole
(core/config/conventions/pull-promotion.md), so a key the release adds to ITS pytest.ini never
reaches a deployment that already has one, and the repo-root conftest.py does not travel with a
release at all. Two kinds of key cost that deployment a hand edit at every release that added one:
a marker the tests use (a collection ERROR under --strict-markers, a warning without it) and the
tmp_path retention cap (the defaults keep three sessions of every tmp_path; one killed chunk
left 7.1 GB). This file sits under core/, which an install replaces, and pytest loads it for every
run that collects core/scripts/tests or core/tests/gates. It supplies both, and only where the
active ini is silent: a value the deployment's own ini sets wins.

pytest.ini stays the declaration this checkout reads, so the two tables below are its copy;
core/scripts/tests/test_core_conftest_release_ini.py fails when they differ, so a key added to
one cannot miss the other.
"""

_RELEASE_MARKERS = {
    "daemon_integration": "spawns/counts real OS daemons; run only in a quiescent window (not with a live daemon)",
    "fleet_layout": ("assumes a populated multi-agent layout (peer agent dirs with content, peer liveness, or "
                     "forked Bodies); deselect on a single-agent deployment with -m \"not fleet_layout\""),
    "frontier_world": ("needs the frontier origin's own world data (its completed goal ids, capability catalog, "
                       "fleet agent dirs); run-full-suite deselects on a non-frontier self_role"),
    "tree_scanner": ("reads the whole test/script tree at collection; "
                     "run-scoped-suite adds it to any selection touching a source file"),
}
_RELEASE_INI_DEFAULTS = {
    "tmp_path_retention_policy": "failed",
    "tmp_path_retention_count": "1",
}


def pytest_addoption(parser):
    # Re-declaring a built-in option replaces its default and leaves the ini lookup alone,
    # so a key the active ini file sets still decides (measured on pytest 7.4.4 and 9.2.0).
    for name, default in _RELEASE_INI_DEFAULTS.items():
        parser.addini(name, "release default from core/conftest.py; the active ini file's own value wins",
                      default=default)


def pytest_configure(config):
    declared = {line.split(":", 1)[0].split("(")[0].strip() for line in config.getini("markers")}
    for name, text in _RELEASE_MARKERS.items():
        if name not in declared:
            config.addinivalue_line("markers", "%s: %s" % (name, text))
