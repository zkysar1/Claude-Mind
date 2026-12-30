#!/usr/bin/env python3
"""confidentiality-scan.py — fail-closed scan of a PLANTED tree for private data ().

The seed copies `core/`, `.claude/rules/` and `CLAUDE.md` whole. The only older
check, the project-term blocklist, runs on the SOURCE before the transforms, so
nothing ever looked at what actually lands in the destination: private data
reached the staging repo and every merge republished it. This scan reads the
STAGED DESTINATION tree (every file of every type, after the transforms and after
the destination's own preserved files are in place) and refuses to let it be
committed or pushed.

Usage:
  confidentiality-scan.py TREE [--source ROOT] [--verdict-out F] [--pr-body-out F]
                               [--max-findings N] [--max-file-bytes N]
  confidentiality-scan.py --self-test

EXIT CODES (guard-5430: a gate's code must tell BLOCKED from COULD-NOT-RUN)
  0  CLEAN        nothing found
  3  BLOCKED      one or more findings
  4  COULD-NOT-RUN  the verdict is unknown: unreadable registry, unreadable tree,
                 an unreadable fleet manifest, an unreadable deployment-local
                 sentinel list, a rule or a listed owner term that failed its own
                 canary, any unexpected error
  2  usage
  A Python crash exits 1; callers treat every code other than 0 as a refusal and
  every code other than 3 as "could not run", never as a pass.

WHAT IS CHECKED (classes)
  named-entity      client / deployment names derived at run time from the source
                    registry, plus registry entries sitting in the destination, plus
                    (an OPTIONAL source) the deployment's own sentinels: owner, handle,
                    workspace directory, matched anywhere in a file or a path
  personal-id       an email address outside the short example allowlist
  network-cloud-id  tailnet and private addresses, cloud account ids and ARNs,
                    instance / bucket / table identifiers, fleet addresses and
                    qualified host names derived from the fleet manifest, and
                    Windows default machine names (a DESKTOP or LAPTOP prefix
                    and a generated suffix)
  secret            well-known credential shapes (high-precision only)
  compliance-vocab  compliance acronyms and contract-clause language
  scan-integrity    a file the scan could not read in full: oversized, or a compressed
                    container (gzip, zip and kin) whose contents are opaque to it

DERIVED, NEVER TYPED. Names and resource ids come from `core/config/environments/*.yaml` of the
SOURCE. Fleet addresses and qualified host names come from the fleet manifest, read at BOTH of its
locations (g-115-13036): `core/config/fleet-manifest.yaml` of the SOURCE (older tags still ship one)
and `<world>/config/fleet-manifest.yaml` of the world the scan runs in (the current manifest is
deployment data and lives there, g-115-13016). So no deployment name is written into a shipped file.
A registry entry may declare `public_name: true` to say its NAME is framework lore (the promotion
chain); that never covers its resource ids, and any entry without it is protected (new
entries fail closed). The owner terms come from the one list the seed engine already reads, the
`sentinels:` of the world overlay the seed manifest points at (core/scripts/_seed_local_overlay.py);
an absent list is a DECLARED zero in the summary, a present one that cannot be read is COULD-NOT-RUN.
The fleet manifest gets the same posture: each location's node count is stated, a source with no
manifest at either location is a DECLARED zero and never a silent one, and a present manifest that
cannot be read is COULD-NOT-RUN.
Detail: core/config/conventions/confidentiality-scan.md.

NO BYPASS. The in-file exemption marker of the project-term blocklist is not read
here, and there is no flag that downgrades a finding.

THE VERDICT NEVER CARRIES THE MATCHED TEXT. A finding is `path:line class/rule` plus
an 8-hex fingerprint of the matched text. The PR-body section names no path and is safe
to publish. The operator listing is NOT: for a `path-name` or `registry-entry` finding
the path itself carries the protected name, so keep that listing out of pull requests
and board posts and quote the counts instead.

SELF-HOSTING. This file ships in the seed and is scanned by itself, so every
secret-, address- or vocabulary-shaped literal here is assembled from fragments.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _peer_registry import ENV_REGISTRY_REL, GENERIC_ENV_ENTRY, is_deployment_registry_entry  # noqa: E402

VERSION = 1
EXIT_CLEAN, EXIT_USAGE, EXIT_BLOCKED, EXIT_CANNOT = 0, 2, 3, 4
DEFAULT_MAX_FILE_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_FINDINGS = 200
PER_FILE_RULE_LISTING = 3          # listed hits per (file, rule); counts stay exact
FLEET_MANIFEST_REL = "core/config/fleet-manifest.yaml"      # the SOURCE tree's own copy: older tags still ship one
WORLD_FLEET_MANIFEST_REL = "config/fleet-manifest.yaml"     # under the world dir: where the current manifest lives
SEED_MANIFEST_REL = "core/config/seed-manifest.yaml"
OWNER_TERM_EXEMPT_NAMES = frozenset({"LICENSE"})   # the copyright holder is named there on purpose
CLASS_ORDER =("named-entity", "network-cloud-id", "personal-id", "secret",
               "compliance-vocab", "scan-integrity")
# Containers whose contents the scan cannot read: a file that starts this way is a finding,
# the same as an oversized one (an unreadable file is never a skip). A bare tar is not here:
# its members sit uncompressed in the bytes the scan already reads.
CONTAINER_MAGICS = (b"\x1f\x8b", b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\xfd7zXZ\x00",
                    b"7z\xbc\xaf\x27\x1c", b"\x28\xb5\x2f\xfd", b"Rar!\x1a\x07")


def _j(*parts: str) -> str:
    return "".join(parts)


class DerivationError(Exception):
    """The protected-term set could not be derived: COULD-NOT-RUN, never an empty set."""


class ScanError(Exception):
    """The tree could not be read in full: COULD-NOT-RUN."""


# ---------------------------------------------------------------- derivation
# Registry keys that never name a protected thing. Every OTHER string (or large
# integer) value on a non-generic entry is a resource identifier and is protected,
# so a key added to the schema later fails closed instead of silently shipping.
NON_IDENTIFIER_KEYS = frozenset({"backend", "region", "known_agents", "public_name",
                                 "environment_id", "framework_origin"})
STOP_TERMS = frozenset({"local", "default", "example", "test", "dev", "prod", "staging", "true", "false"})
MIN_IDENTIFIER_LEN = 6


def _norm(s: str) -> str:
    """The comparison form: ASCII-lowercase, underscore folded to hyphen."""
    return s.lower().replace("_", "-")


def _strings(value, out: list) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, int) and value >= 100000:
        out.append(str(value))
    elif isinstance(value, dict):
        for k, v in value.items():
            if str(k) not in NON_IDENTIFIER_KEYS:
                _strings(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _strings(v, out)


@dataclass
class Derivation:
    names: dict = field(default_factory=dict)         # normalized -> original
    identifiers: dict = field(default_factory=dict)
    addresses: dict = field(default_factory=dict)
    public_stems: frozenset = frozenset()
    registry_entries: int = 0
    fleet_nodes: int = 0                              # nodes read, both locations together
    fleet_nodes_source: int = 0                       # ... from the SOURCE tree's own manifest
    fleet_nodes_world: int = 0                        # ... from <world>/config/
    fleet_source_state: str = "absent"                # read | absent (see _fleet_clause)
    fleet_world_state: str = "absent"                 # read | absent | unresolved (no world directory could be resolved)
    _by_term: dict = field(default_factory=dict, repr=False)
    _rx: Optional[re.Pattern] = field(default=None, repr=False)
    owner_terms: dict = field(default_factory=dict)   # lowercase -> as listed: the deployment's own sentinels
    owner_source: str = "not-declared"                # overlay | absent | not-declared (see _derive_owner_terms)
    _owner_rx: Optional[re.Pattern] = field(default=None, repr=False)

    def finalize(self) -> "Derivation":
        self._by_term = {}
        for kind, table in (("derived-name", self.names), ("derived-identifier", self.identifiers),
                            ("derived-address", self.addresses)):
            for norm in table:
                self._by_term.setdefault(norm.encode("utf-8"), (kind, norm))
        terms = sorted(self._by_term, key=len, reverse=True)
        self._rx = (re.compile(rb"(?<![a-z0-9])(?:" + b"|".join(re.escape(t) for t in terms) + rb")(?![a-z0-9])")
                    if terms else None)
        # Owner terms are NOT whole-word: a handle or a workspace name is glued into slugs, paths and
        # run-on tokens, and a boundary would make exactly those terms dead (guard-6233).
        owner = sorted((t.encode("utf-8") for t in self.owner_terms), key=len, reverse=True)
        self._owner_rx = re.compile(b"|".join(re.escape(t) for t in owner)) if owner else None
        return self

    def protected_terms(self) -> list:
        return sorted({*self.names.values(), *self.identifiers.values(), *self.addresses.values()})

    def matches(self, text: str) -> bool:
        return bool(self._rx and self._rx.search(_norm(text).encode("utf-8", "replace")))

    def counts(self) -> dict:
        return {"registry_entries": self.registry_entries, "public_names_declared": len(self.public_stems),
                "protected_names": len(self.names), "protected_identifiers": len(self.identifiers),
                "protected_addresses": len(self.addresses), "fleet_nodes": self.fleet_nodes,
                "fleet_nodes_source": self.fleet_nodes_source, "fleet_source_state": self.fleet_source_state,
                "fleet_nodes_world": self.fleet_nodes_world, "fleet_world_state": self.fleet_world_state,
                "owner_terms": len(self.owner_terms), "owner_terms_source": self.owner_source}


def _load_yaml(path: Path):
    try:
        import yaml
    except ImportError as e:  # the scan cannot know the protected set without it
        raise DerivationError(f"PyYAML is not importable: {e}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as e:
        raise DerivationError(f"cannot parse {path.name}: {type(e).__name__}")


def _owner_key(term: str) -> str:
    """The matching form of an owner term: ASCII-lowercase only, exactly what bytes.lower() does to the
    file side, so a term always matches itself whatever its alphabet (str.lower() would also fold a
    non-ASCII capital that the file side leaves alone, and that term could never match)."""
    return term.strip().encode("utf-8").lower().decode("utf-8")


def _derive_owner_terms(root: Path) -> tuple:
    """The deployment's own sentinels (owner, handle, workspace), an OPTIONAL term source ().

    The registry and the fleet manifest cannot name them, and a shipped file must not. The seed engine already
    reads them from the world overlay its manifest points at (`local_overlay` placeholder, `sentinels:`), so
    that list is the ONE source, read at run time and never copied. Returns (terms, state): `overlay` (the
    file is present, and may list none), `absent` (the manifest names an overlay no file backs, the right
    state at a destination whose source is already scrubbed) or `not-declared` (no manifest names one). The
    caller declares the state in its summary; a count of 0 never reads as a pass by itself. A PRESENT overlay
    that cannot be read raises DerivationError: a half-read list would read as a clean tree (rb-100152)."""
    manifest = root / SEED_MANIFEST_REL
    if not manifest.is_file():
        return {}, "not-declared"
    data = _load_yaml(manifest)
    transformations = data.get("transformations") if isinstance(data, dict) else None
    try:
        from _seed_local_overlay import OverlayError, sentinel_report
        rows = sentinel_report(transformations or [])
    except OverlayError as e:
        raise DerivationError(f"the deployment-local sentinel list is unreadable: {e}")
    if not rows:
        return {}, "not-declared"
    terms = {}
    for _name, _path, _present, toks in rows:
        for tok in toks:
            terms.setdefault(_owner_key(tok), tok.strip())
    return terms, ("overlay" if any(r[2] for r in rows) else "absent")


def _read_fleet_manifest(path: Path, d: Derivation, where: str) -> int:
    """Add the addresses and qualified host names ONE fleet manifest lists to D; return how many nodes it holds.

    A manifest that is present but cannot be read raises (COULD-NOT-RUN, naming WHERE it sat): a half-read
    list reads as a clean tree. Both locations go through this one reader (g-115-13036)."""
    try:
        data = _load_yaml(path)
    except DerivationError as e:
        raise DerivationError(f"{where} fleet manifest: {e}")
    nodes = data.get("nodes") if isinstance(data, dict) else None
    if nodes is not None and not isinstance(nodes, list):
        raise DerivationError(f"{where} fleet manifest 'nodes' is not a list")
    held = 0
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        held += 1
        addr = n.get("addr")
        if isinstance(addr, str) and addr.strip():
            d.addresses.setdefault(_norm(addr.strip()), addr.strip())
        host = n.get("host")
        # A bare label is the fleet's provenance idiom in hundreds of shipped
        # files; only a qualified name or an address identifies a machine.
        if isinstance(host, str) and ("." in host or ":" in host):
            d.addresses.setdefault(_norm(host.strip()), host.strip())
    return held


def derive(source_root, world_dir=None) -> Derivation:
    """Derive the protected terms from SOURCE_ROOT's registry and fleet manifest.

    The fleet manifest is read at BOTH of its locations (g-115-13036): SOURCE_ROOT's own
    `core/config/fleet-manifest.yaml` and `<world>/config/fleet-manifest.yaml`, each counted on its own.
    WORLD_DIR None resolves the world exactly as the owner-term overlay does (`_world_config`, so MIND_WORLD
    pins it); a path is used as given and the resolver is never consulted, which is how a canary or a test
    keeps the real world out of a scan.

    Deliberately NOT `_peer_registry.load_env_registry`: that loader is fail-open
    (an unparseable entry yields fewer entries), which is the right posture for a
    routing consumer and the wrong one here. A hidden entry means a hidden term.
    """
    root = Path(source_root)
    reg_dir = root / ENV_REGISTRY_REL
    if not reg_dir.is_dir():
        raise DerivationError(f"registry directory not found: {ENV_REGISTRY_REL}")
    d = Derivation()
    entries = []
    for p in sorted(reg_dir.glob("*.yaml")):
        rel = f"{ENV_REGISTRY_REL}/{p.name}"
        data = _load_yaml(p)
        if not isinstance(data, dict):
            raise DerivationError(f"{p.name} is not a mapping")
        if p.name == GENERIC_ENV_ENTRY or not is_deployment_registry_entry(rel):
            continue
        entries.append((p.stem, data))
    d.registry_entries = len(entries)
    public_stems, public_ids = set(), set()
    for stem, data in entries:
        if data.get("public_name") is True:
            public_stems.add(stem)
            public_ids.add(_norm(stem))
            if isinstance(data.get("environment_id"), str):
                public_ids.add(_norm(data["environment_id"]))
    for stem, data in entries:
        cands = []
        if _norm(stem) not in public_ids:
            cands.append(stem)
        for key in ("environment_id", "framework_origin"):
            v = data.get(key)
            if isinstance(v, str) and v.strip() and _norm(v.strip()) not in public_ids:
                cands.append(v.strip())
        for c in cands:
            if _norm(c) not in STOP_TERMS:
                d.names.setdefault(_norm(c), c)
        found: list = []
        for k, v in data.items():
            if str(k) not in NON_IDENTIFIER_KEYS:
                _strings(v, found)
        for s in found:
            s = s.strip()
            if len(s) >= MIN_IDENTIFIER_LEN and _norm(s) not in STOP_TERMS:
                d.identifiers.setdefault(_norm(s), s)
    legacy = root / FLEET_MANIFEST_REL
    if legacy.is_file():
        d.fleet_nodes_source, d.fleet_source_state = _read_fleet_manifest(legacy, d, "source tree"), "read"
    if world_dir is None:
        from _world_config import _resolve_world_dir  # noqa: PLC0415  (the resolver the owner-term overlay reads through)
        world_dir = _resolve_world_dir()
    if world_dir is None:
        d.fleet_world_state = "unresolved"
    elif (Path(world_dir) / WORLD_FLEET_MANIFEST_REL).is_file():
        d.fleet_nodes_world = _read_fleet_manifest(Path(world_dir) / WORLD_FLEET_MANIFEST_REL, d, "world")
        d.fleet_world_state = "read"
    d.fleet_nodes = d.fleet_nodes_source + d.fleet_nodes_world
    d.public_stems = frozenset(public_stems)
    d.owner_terms, d.owner_source = _derive_owner_terms(root)
    return d.finalize()


# ---------------------------------------------------------------- shape rules
EXAMPLE_EMAIL_DOMAINS = frozenset({"example.com", "example.org", "example.net", "example.edu", "test.com", "t.com"})
RESERVED_EMAIL_TLDS = frozenset({"invalid", "example", "test", "localhost", "local"})
# Systemd unit file suffixes are not email TLDs (: tick@a.timer, x@y.timer in test fixtures)
RESERVED_UNIT_SUFFIXES = frozenset({"timer", "service", "socket", "target", "path", "mount", "swap"})
EXACT_ALLOWED_ADDRESSES = frozenset({_j("noreply", "@", "anthropic.com")})
EXAMPLE_PRIVATE_NETS = frozenset({"10.0.0", "10.0.1", "192.168.0", "192.168.1", "172.16.0"})
# The numbered placeholder an owner redaction writes in place of a fleet address (
# acceptance: a redacted tree must pass its own gate). It relaxes the SHAPE rule only: a real
# fleet address is derived from the manifest and caught exactly, whatever net it sits in.
EXAMPLE_TAILNET_NETS = frozenset({"100.64.0"})
# A resource name is a documentation placeholder only when EVERY label of it is built from
# placeholder words (`my-bucket`, `example-bucket-1`, `your-bucket-name`). A substring test
# let any real name through that merely contained one (`...-uploads-bucket`, `username-...`,
# `...-testing-...`), which is a false clean for exactly the names the registry does not hold.
_PLACEHOLDER_LABEL_RX = re.compile(r"(?:example|bucket|your|my|foo|bar|test|sample|dummy|placeholder|name|xxx|\d+)+")
_PLACEHOLDER_TEMPLATE_RX = re.compile(r"[<{$]")


def _placeholder_name(name: str) -> bool:
    if _PLACEHOLDER_TEMPLATE_RX.search(name):
        return True
    labels = [x for x in re.split(r"[-_.]", name.lower()) if x]
    return bool(labels) and all(_PLACEHOLDER_LABEL_RX.fullmatch(x) for x in labels)


@dataclass
class Rule:
    cls: str
    name: str
    rx: re.Pattern
    check: Optional[Callable] = None     # (match, text) -> bool ; None means every match is a finding
    gate: tuple = ()                     # lowercase byte tokens; any present => the regex runs
    pos: str = ""                        # self-test canary that MUST fire
    neg: str = ""                        # self-test canary that must NOT fire


def _synthetic_account(acct: str) -> bool:
    return (len(set(acct)) == 1 or acct in {"123456789012", "012345678901", "210987654321"}
            or re.fullmatch(r"(\d)\1{3}(\d)\2{3}(\d)\3{3}", acct) is not None)


def _chk_email(m, text) -> bool:
    local, domain = m.group(1), m.group(2).lower()
    if len(local) > 40:                                   # a message id, not a person
        return False
    if not any(c.isalnum() for c in local):               # no letter or digit: a diff marker before a decorator
        return False
    if f"{local.lower()}@{domain}" in EXACT_ALLOWED_ADDRESSES:
        return False
    labels = domain.split(".")
    if "example" in labels or labels[-1] in RESERVED_EMAIL_TLDS:
        return False
    if labels[-1] in RESERVED_UNIT_SUFFIXES:            # a systemd unit name, not an address (tick@a.timer)
        return False
    if domain in EXAMPLE_EMAIL_DOMAINS or domain.endswith(".users.noreply.github.com"):
        return False
    if local.lower() == "git":
        return False                                      # the ssh service account, never a person
    k = m.start()
    while k > 0 and text[k - 1] not in " \t\r\n\"'<>()[]{}`,;":
        k -= 1
    tok = text[k:m.start()]
    cut = tok.rfind("://")
    if cut != -1 and not any(c in tok[cut + 3:] for c in "/?#"):
        return False                                      # URL userinfo: nothing path-like between scheme and '@'
    return True                                           # an address inside a URL query, path or href is still a person


def _octets(m):
    parts = [int(x) for x in m.group(0).split(".")]
    return parts if len(parts) == 4 and all(0 <= p <= 255 for p in parts) else None


def _chk_tailnet_v4(m, text) -> bool:
    o = _octets(m)
    if not (o and o[0] == 100 and 64 <= o[1] <= 127):
        return False
    return ".".join(str(x) for x in o[:3]) not in EXAMPLE_TAILNET_NETS


def _chk_private_v4(m, text) -> bool:
    o = _octets(m)
    if not o or o[0] == 100:
        return False
    return ".".join(str(x) for x in o[:3]) not in EXAMPLE_PRIVATE_NETS


def _chk_arn(m, text) -> bool:
    service, acct, resource = m.group(1), m.group(3), m.group(4)
    if len(acct) == 12:
        return not _synthetic_account(acct)
    if acct == "" and service == "s3":
        return not _placeholder_name(resource.split("/")[0])
    return False


def _chk_account(m, text) -> bool:
    acct = m.group(1) or m.group(2)
    return bool(acct) and not _synthetic_account(acct)


def _chk_resource_id(m, text) -> bool:
    tail = m.group(0).split("-", 1)[1]
    return any(c.isdigit() for c in tail) and len(set(tail)) > 2


def _chk_s3(m, text) -> bool:
    return not _placeholder_name(m.group(1))


def _chk_access_key(m, text) -> bool:
    return not m.group(0).endswith("EXAMPLE")


def _chk_api_token(m, text) -> bool:
    tok = m.group(0)
    if not tok.startswith("sk-"):
        return True
    body = tok[3:]
    return any(c.isdigit() for c in body) and any(c.islower() for c in body) and any(c.isupper() for c in body)


def _rx(p: str, flags: int = 0) -> re.Pattern:
    return re.compile(p, flags | re.ASCII)


_ACRONYMS = _j("HIP", "AA") + "|" + _j("B", "AA") + "|" + _j("N", "DA")
_IPV4_RX = _rx(r"(?<![0-9.])(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2}|10(?:\.\d{1,3}){3}"
               r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|192\.168(?:\.\d{1,3}){2})(?![0-9]|\.[0-9])")

SHAPE_RULES: list = [
    Rule("personal-id", "email",
         _rx(r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]{1,64})@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})"),
         _chk_email, (b"@",),
         pos=_j("write to ", "pat.lee", "@", "private-mail", ".net", " today"),
         neg=_j("write to ", "pat.lee", "@", "example", ".com", " today")),
    Rule("network-cloud-id", "tailnet-ipv4", _IPV4_RX, _chk_tailnet_v4, (b"100.",),
         pos=_j("host ", "100", ".101.102.103"), neg=_j("host ", "100", ".63.1.2")),
    Rule("network-cloud-id", "private-ipv4", _IPV4_RX, _chk_private_v4, (b"10.", b"172.", b"192.168"),
         pos=_j("host ", "10", ".63.163.9"), neg=_j("host ", "10", ".0.0.5")),
    Rule("network-cloud-id", "tailnet-ipv6", _rx(_j("fd7a", ":115c:", "a1e0:"), re.I), None, (b"fd7a:",),
         pos=_j("addr ", "fd7a", ":115c:", "a1e0::1"), neg="addr fd00::1"),
    Rule("network-cloud-id", "tailnet-name", _rx(r"\b[a-z0-9][a-z0-9-]*\.ts\.net\b", re.I), None, (_j(".ts", ".net").encode(),),
         pos=_j("box-1.tail", "1234.ts", ".net"), neg="see tailscale.example/kb"),
    Rule("network-cloud-id", "windows-default-hostname",
         _rx(r"\b(?:desktop|laptop)-(?=[a-z0-9]*[0-9])[a-z0-9]{6,9}\b", re.I), None, (b"desktop-", b"laptop-"),
         pos=_j("measured on ", "LAPTOP-", "Q7XJ2K9L"), neg="measured on laptop-host, desktop-1080p and laptop-sleeve"),
    Rule("network-cloud-id", "aws-arn", _rx(r"\barn:aws[a-z-]*:([a-z0-9-]+):([a-z0-9-]*):([0-9]{0,12}):([^\s\"'<>)\]]+)"),
         _chk_arn, (b"arn:",),
         pos=_j("arn:aws:iam::", "8913", "7728", "5145", ":role/Admin"),
         neg=_j("arn:aws:iam::", "123456789012", ":role/Admin")),
    Rule("network-cloud-id", "aws-account-id",
         _rx(r"\b(?:aws[_ -]?)?acc(?:oun)?t[_ -]?id\b[^0-9\n]{0,12}([0-9]{12})\b|\b([0-9]{12})\.dkr\.ecr\.", re.I),
         _chk_account, (b"acc", b".dkr.ecr."),
         pos=_j("account", "_id: ", "8913", "7728", "5145"), neg=_j("account", "_id: ", "123456789012")),
    Rule("network-cloud-id", "aws-resource-id",
         _rx(r"\b(?:i|vpc|subnet|sg|eni|ami|vol|snap|rtb|igw|eipalloc)-(?:[0-9a-f]{17}|[0-9a-f]{8})\b"),
         _chk_resource_id, (),
         pos=_j("id ", "i-", "0a1b2c3d4e5f60718"), neg=_j("id ", "i-", "deadbeef")),
    Rule("network-cloud-id", "s3-uri", _rx(r"\bs3://([A-Za-z0-9][A-Za-z0-9._-]{2,62})"), _chk_s3,
         (_j("s3", ":", "//").encode(),),
         pos=_j("copy ", "s3:", "//acme-prod-archive/key"), neg=_j("copy ", "s3:", "//my-bucket/key")),
    Rule("secret", "aws-access-key-id", _rx(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), _chk_access_key, (b"akia", b"asia"),
         pos=_j("key ", "AK", "IA", "Z7Q2M4N6P8R0S2T4"), neg=_j("key ", "AK", "IA", "IOSFODNN7EXAMPLE")),
    Rule("secret", "private-key-block",
         _rx(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----(?:\\[rn]|\s)*[A-Za-z0-9+/=]{40,}"), None, (b"private key",),
         pos=_j("-----BEGIN ", "PRIVATE KEY-----", "\\n", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2),
         neg=_j("-----BEGIN ", "PRIVATE KEY-----", "\\n", "MIIBVQIBADAN", "\\n-----END")),
    Rule("secret", "vcs-token", _rx(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}\b"), None,
         (b"ghp_", b"gho_", b"ghu_", b"ghs_", b"ghr_", b"github_pat_"),
         pos=_j("tok ", "gh", "p_", "a" * 36), neg=_j("tok ", "gh", "p_", "a" * 10)),
    Rule("secret", "chat-token",
         _rx(r"\bxox[abprs]-[A-Za-z0-9-]{10,}|hooks\.slack\.com/services/T[A-Z0-9]{6,}/B[A-Z0-9]{6,}/[A-Za-z0-9]{12,}"), None,
         (b"xox", b"hooks.slack.com"),
         pos=_j("tok ", "xo", "xb-", "1234567890-abcdefghij"), neg=_j("tok ", "xo", "xb-", "12")),
    Rule("secret", "api-token",
         _rx(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}\b|\bAIza[0-9A-Za-z_-]{35}\b|\btskey-[a-z]+-[A-Za-z0-9]{10,}"),
         _chk_api_token, (b"sk-", b"aiza", b"tskey-"),
         pos=_j("tok ", "sk", "-", "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dE3fG5"),
         neg=_j("tok ", "sk", "-", "TEST-CANARY-NOT-A-REAL-KEY-VALUE-XYZ")),
    Rule("secret", "jwt", _rx(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), None, (b"eyj",),
         pos=_j("tok ", "ey", "JhbGciOiJIUzI1NiJ9", ".", "ey", "JzdWIiOiIxMjM0NTY3ODkwIn0", ".", "a1B2" * 6),
         neg="tok abc.def.ghi"),
    Rule("compliance-vocab", "acronym", _rx(r"\b(?:" + _ACRONYMS + r")\b"), None, (),
         pos=_j("covered by ", "HIP", "AA", " rules"), neg=_j("covered by ", "Hip", "aa", " rules")),
    Rule("compliance-vocab", "contract-language",
         _rx(r"\b(?:indemnif(?:ication|y)|confidentiality|termination|non-?compete|limitation of liability|liability|"
             r"arbitration|governing[- ]law|warranty|exclusivity|renewal|payment|contract(?:ual)?|agreement|msa|sow)"
             r"\s+clauses?\b|\b(?:business associate|non-?disclosure|master services?)\s+agreements?\b",
             re.I),
         None, (b"clause", b"agreement"),
         pos=_j("the ", "indemnification ", "clause", " survives"), neg="the where clause of the query"),
]


# ---------------------------------------------------------------- scanning
def _fp(text: str) -> str:
    return hashlib.sha256(text.lower().encode("utf-8", "replace")).hexdigest()[:8]


class _Sink:
    """Accumulates exact counts and a capped, ordered listing."""

    def __init__(self, max_findings: int):
        self.max = max_findings
        self.counts = {c: 0 for c in CLASS_ORDER}
        self.rule_counts: dict = {}
        self.findings: list = []
        self.truncated = False
        self.flagged: set = set()
        self._per: dict = {}

    def add(self, path, line, cls, rule, fp):
        self.counts[cls] += 1
        key = f"{cls}/{rule}"
        self.rule_counts[key] = self.rule_counts.get(key, 0) + 1
        self.flagged.add(path)
        n = self._per.get((path, rule), 0) + 1
        self._per[(path, rule)] = n
        if n > PER_FILE_RULE_LISTING or len(self.findings) >= self.max:
            self.truncated = True
            return
        self.findings.append({"path": path, "line": line, "class": cls, "rule": rule, "fp": fp})


def scan_text(rel: str, data: bytes, deriv: Derivation, sink: _Sink, rules=None) -> None:
    """Apply every rule to one file's bytes. The ONE code path: the tree scan and the
    self-test canaries both run through here."""
    rules = SHAPE_RULES if rules is None else rules
    lb = data.lower()
    text = data.decode("latin-1")
    nl: list = []

    def line_of(pos: int) -> int:
        if not nl:
            nl.extend(m.start() for m in re.finditer("\n", text))
            nl.append(len(text) + 1)
        return bisect.bisect_left(nl, pos) + 1

    if deriv._rx is not None:
        nb = lb.replace(b"_", b"-")
        for m in deriv._rx.finditer(nb):
            kind, norm = deriv._by_term[m.group(0)]
            cls = "named-entity" if kind == "derived-name" else "network-cloud-id"
            sink.add(rel, line_of(m.start()), cls, kind, _fp(norm))
    if deriv._owner_rx is not None and Path(rel).name not in OWNER_TERM_EXEMPT_NAMES:
        for m in deriv._owner_rx.finditer(lb):
            sink.add(rel, line_of(m.start()), "named-entity", "owner-term", _fp(m.group(0).decode("utf-8", "replace")))
    cache: dict = {}
    for rule in rules:
        if rule.gate and not any(g in lb for g in rule.gate):
            continue
        hits = cache.get(id(rule.rx))
        if hits is None:
            hits = cache[id(rule.rx)] = list(rule.rx.finditer(text))
        for m in hits:
            if rule.check is None or rule.check(m, text):
                sink.add(rel, line_of(m.start()), rule.cls, rule.name, _fp(m.group(0)))


def _path_findings(rel: str, deriv: Derivation, sink: _Sink) -> None:
    if is_deployment_registry_entry(rel):
        stem = Path(rel).stem
        if stem not in deriv.public_stems:
            sink.add(rel, 0, "named-entity", "registry-entry", _fp(stem))
    if deriv._rx is not None:
        nb = _norm(rel).encode("utf-8", "replace")
        for m in deriv._rx.finditer(nb):
            kind, norm = deriv._by_term[m.group(0)]
            if kind == "derived-name":
                sink.add(rel, 0, "named-entity", "path-name", _fp(norm))
    if deriv._owner_rx is not None:
        for m in deriv._owner_rx.finditer(rel.lower().encode("utf-8", "replace")):
            sink.add(rel, 0, "named-entity", "owner-term-path", _fp(m.group(0).decode("utf-8", "replace")))


def _list_files(tree: Path) -> list:
    if (tree / ".git").exists():
        try:
            proc = subprocess.run(["git", "-C", tree.as_posix(), "ls-files", "--cached", "--others",
                                   "--exclude-standard", "-z"], capture_output=True)
        except OSError as e:
            raise ScanError(f"git unavailable: {e}")
        if proc.returncode != 0:
            raise ScanError(f"git ls-files failed (rc={proc.returncode})")
        return sorted({r for r in proc.stdout.decode("utf-8", "surrogateescape").split("\0") if r})
    out = []
    for dp, dn, fn in os.walk(tree):
        dn[:] = [d for d in dn if d != ".git"]
        for f in fn:
            out.append(Path(dp, f).relative_to(tree).as_posix())
    return sorted(out)


def _is_container(data: bytes) -> bool:
    return data.startswith(CONTAINER_MAGICS) or (data[:3] == b"BZh" and data[4:10] == b"1AY&SY")


def _scan_other_views(rel: str, data: bytes, deriv: Derivation, sink: _Sink) -> None:
    """Read what the latin-1 pass cannot see through.

    A compressed container cannot be read at all, so it is a finding, like an oversized
    file, never a skip. UTF-16 text interleaves NULs, so no rule matches it as latin-1:
    decode it both ways and scan the result."""
    if _is_container(data):
        sink.add(rel, 0, "scan-integrity", "opaque", _fp(rel))
        return
    if b"\x00" in data:
        for enc in ("utf-16-le", "utf-16-be"):
            view = data.decode(enc, "ignore").encode("utf-8")
            if view != data:
                scan_text(rel, view, deriv, sink)


def scan_tree(tree, deriv: Derivation, *, max_findings: int = DEFAULT_MAX_FINDINGS,
              max_file_bytes: int = DEFAULT_MAX_FILE_BYTES) -> dict:
    tree = Path(tree)
    if not tree.is_dir():
        raise ScanError(f"not a directory: {tree}")
    sink = _Sink(max_findings)
    digests, files_scanned, bytes_scanned, symlinks = [], 0, 0, 0
    for rel in _list_files(tree):
        p = tree / rel
        if p.is_symlink():
            # git commits a link's name and its target text. Neither is followed; both are read.
            symlinks += 1
            try:
                blob = os.readlink(p).encode("utf-8", "surrogateescape")
            except OSError as e:
                raise ScanError(f"cannot read link {rel}: {type(e).__name__}")
            digests.append(f"{rel}\0link:{hashlib.sha256(blob).hexdigest()}\n")
            _path_findings(rel, deriv, sink)
            scan_text(rel, blob, deriv, sink)
            continue
        if not p.is_file():
            continue
        try:
            size = p.stat().st_size
            if size > max_file_bytes:
                sink.add(rel, 0, "scan-integrity", "unscannable", _fp(rel))
                digests.append(f"{rel}\0size:{size}\n")
                continue
            data = p.read_bytes()
        except OSError as e:
            raise ScanError(f"cannot read {rel}: {type(e).__name__}")
        files_scanned += 1
        bytes_scanned += len(data)
        digests.append(f"{rel}\0{hashlib.sha256(data).hexdigest()}\n")
        _path_findings(rel, deriv, sink)
        scan_text(rel, data, deriv, sink)
        _scan_other_views(rel, data, deriv, sink)
    if files_scanned == 0 and symlinks == 0 and not sink.counts["scan-integrity"]:
        # A scan that read nothing says nothing: an empty directory, a mis-pointed path or an
        # index that lists no file would otherwise come back CLEAN (guard-5913, rb-8477).
        raise ScanError("the tree held no readable file: a scan that read nothing is not a verdict")
    order = {c: i for i, c in enumerate(CLASS_ORDER)}
    findings = sorted(sink.findings, key=lambda f: (order[f["class"]], f["path"], f["line"], f["rule"]))
    total = sum(sink.counts.values())
    return {
        "scanner": "confidentiality-scan", "version": VERSION,
        "verdict": "BLOCKED" if total else "CLEAN",
        "files_scanned": files_scanned, "bytes_scanned": bytes_scanned, "symlinks": symlinks,
        "tree_digest": hashlib.sha256("".join(sorted(digests)).encode("utf-8", "surrogateescape")).hexdigest(),
        "counts": dict(sink.counts), "rules": dict(sorted(sink.rule_counts.items())),
        "files_flagged": len(sink.flagged), "findings": findings, "truncated": sink.truncated,
        "derivation": deriv.counts(),
    }


# ---------------------------------------------------------------- self-test
def self_test() -> list:
    """A rule that can never match is the silent zero this gate exists to refuse
    (the first calibration run of this very scan printed one). Every rule must fire
    on its positive canary and stay quiet on its negative, through the same code
    path as the tree scan."""
    failures = []
    empty = Derivation().finalize()
    for rule in SHAPE_RULES:
        for label, text, want in (("positive", rule.pos, True), ("negative", rule.neg, False)):
            sink = _Sink(50)
            scan_text("canary.txt", text.encode("utf-8"), empty, sink, rules=[rule])
            got = any(f["rule"] == rule.name for f in sink.findings)
            if got != want:
                failures.append(f"rule {rule.cls}/{rule.name}: {label} canary {'did not fire' if want else 'fired'}")
    # The derived-name path and the path rules are not SHAPE_RULES, so the loop above cannot
    # see them: break either and every shape canary stays green while every client name sails
    # through (rb-8092: a docstring that names this failure does not protect the file from
    # it). Run both through the SAME functions the tree scan calls, then run a tiny tree
    # through scan_tree itself so the wiring between them is proven too.
    host = _j("zz-selftest-box", ".internal.invalid")
    probe = Derivation(names={"zz-selftest-name": "zz-selftest-name"},
                       identifiers={"zz-selftest-resource-77": "zz-selftest-resource-77"},
                       addresses={host: host},
                       public_stems=frozenset({"zz-selftest-public"})).finalize()
    for label, text, kind, want in (
            ("name, case and separator folded", "see ZZ_SELFTEST_NAME here", "derived-name", True),
            ("name inside a longer word", "see zz-selftest-names here", "derived-name", False),
            ("resource id", "bucket zz-selftest-resource-77 here", "derived-identifier", True),
            ("address", f"host {host.upper()} here", "derived-address", True)):
        sink = _Sink(50)
        scan_text("canary.txt", text.encode("utf-8"), probe, sink, rules=[])
        if any(f["rule"] == kind for f in sink.findings) != want:
            failures.append(f"{kind}: {label} canary {'did not fire' if want else 'fired'}")
    for label, rel, kind, want in (
            ("name in a path", "docs/zz-selftest-name-notes.md", "path-name", True),
            ("path without the name", "docs/notes.md", "path-name", False),
            ("registry entry", f"{ENV_REGISTRY_REL}/zz-selftest-other.yaml", "registry-entry", True),
            ("registry entry declared public", f"{ENV_REGISTRY_REL}/zz-selftest-public.yaml", "registry-entry", False),
            ("generic registry entry", f"{ENV_REGISTRY_REL}/{GENERIC_ENV_ENTRY}", "registry-entry", False)):
        sink = _Sink(50)
        _path_findings(rel, probe, sink)
        if any(f["rule"] == kind for f in sink.findings) != want:
            failures.append(f"{kind}: {label} canary {'did not fire' if want else 'fired'}")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "clean.txt").write_text("nothing to see\n", encoding="utf-8")
        Path(tmp, "named.txt").write_text("see zz-selftest-name here\n", encoding="utf-8")
        v = scan_tree(tmp, probe)
        if v["verdict"] != "BLOCKED" or v["files_scanned"] != 2 or v["counts"]["named-entity"] != 1:
            failures.append("tree scan: a two-file canary tree did not produce exactly one named-entity finding")
    # The owner-term source (an optional list; empty by default, so the loops above never touch it). One
    # synthetic term goes through the same functions: the content rule, the path rule and the tree walk.
    # The glued and the upper-case shapes are the point: a boundary or a case rule added later would make
    # a real term dead while a plain-text canary stayed green (guard-6233).
    term = "zz-selftest-owner"
    probe_o = Derivation(owner_terms={term: term}, owner_source="overlay").finalize()
    for label, rel, text, want in (
            ("term, case folded", "canary.txt", "signed ZZ-Selftest-Owner here", True),
            ("term glued into a longer word", "canary.txt", "see xxzz-selftest-owner1 here", True),
            ("term inside a path-like string", "canary.txt", "C:/work/ZZ-SELFTEST-OWNER/repo", True),
            ("text without the term", "canary.txt", "see zz-selftest-box here", False),
            ("LICENSE names its holder on purpose", "LICENSE", "Copyright zz-selftest-owner", False),
            ("LICENSE at depth", "vendor/LICENSE", "Copyright zz-selftest-owner", False)):
        sink = _Sink(50)
        scan_text(rel, text.encode("utf-8"), probe_o, sink, rules=[])
        if any(f["rule"] == "owner-term" for f in sink.findings) != want:
            failures.append(f"owner-term: {label} canary {'did not fire' if want else 'fired'}")
    for label, rel, want in (("term in a path", "docs/zz-selftest-owner-notes.md", True),
                             ("path without the term", "docs/notes.md", False)):
        sink = _Sink(50)
        _path_findings(rel, probe_o, sink)
        if any(f["rule"] == "owner-term-path" for f in sink.findings) != want:
            failures.append(f"owner-term-path: {label} canary {'did not fire' if want else 'fired'}")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "clean.txt").write_text("nothing to see\n", encoding="utf-8")
        Path(tmp, "owner.txt").write_text("see zz-selftest-owner here\n", encoding="utf-8")
        v = scan_tree(tmp, probe_o)
        if v["verdict"] != "BLOCKED" or v["files_scanned"] != 2 or v["rules"].get("named-entity/owner-term") != 1:
            failures.append("tree scan: a two-file canary tree did not produce exactly one owner-term finding")
    # The fleet manifest's two locations (). derive() is the ONE function that reads them and no canary
    # above calls it, so a dead world-dir read left every one of them green while a deployment's fleet addresses
    # sailed through (rb-8092). Run derive() itself over a synthetic source holding the legacy copy and a synthetic
    # world holding the current one, each with a node the other lacks, the world passed explicitly so the real
    # world is never read. Disable either read and its check goes red.
    legacy_host = _j("zz-selftest-legacy", ".internal.invalid")
    world_host, world_addr = _j("zz-selftest-world", ".internal.invalid"), _j("zz-selftest-addr", ".internal.invalid")
    with tempfile.TemporaryDirectory() as tmp:
        src, bare_src = Path(tmp, "src"), Path(tmp, "bare-src")
        world, bare_world = Path(tmp, "world"), Path(tmp, "bare-world")
        for root in (src, bare_src):
            Path(root, ENV_REGISTRY_REL).mkdir(parents=True)
        # The two fixtures sit at the LITERAL paths, not at the constants the reads use: a canary built from the
        # constant it tests moves with it and passes over a dead read (the first draft of this block did).
        Path(src, "core", "config").mkdir(parents=True, exist_ok=True)
        Path(src, "core", "config", "fleet-manifest.yaml").write_text(f"nodes:\n  - host: {legacy_host}\n", encoding="utf-8")
        Path(world, "config").mkdir(parents=True)
        Path(world, "config", "fleet-manifest.yaml").write_text(
            f"nodes:\n  - host: {world_host}\n    addr: {world_addr}\n", encoding="utf-8")
        bare_world.mkdir()
        got = derive(src, world_dir=world)
        for label, held in (("source tree", got.fleet_nodes_source), ("world", got.fleet_nodes_world)):
            if held != 1:
                failures.append(f"fleet manifest: the {label} read gave {held} node(s), expected 1")
        if not all(got.matches(t) for t in (legacy_host, world_host, world_addr)):
            failures.append("fleet manifest: a listed address or host is not matched by the derived set")
        tree = Path(tmp, "tree")
        tree.mkdir()
        for name, text in (("clean.txt", "nothing to see\n"), ("legacy.txt", f"host {legacy_host}\n"),
                           ("world.txt", f"host {world_host} addr {world_addr}\n")):
            Path(tree, name).write_text(text, encoding="utf-8")
        v = scan_tree(tree, got)
        if v["verdict"] != "BLOCKED" or v["files_scanned"] != 3 or v["rules"].get("network-cloud-id/derived-address") != 3:
            failures.append("fleet manifest: a three-file canary tree did not produce exactly three derived-address findings")
        none = derive(bare_src, world_dir=bare_world)
        if ((none.fleet_nodes, none.fleet_source_state, none.fleet_world_state) != (0, "absent", "absent")
                or "declared zero" not in _fleet_clause(none.counts())):
            failures.append("fleet manifest: a source with no manifest at either location was not declared as a zero")
    return failures


def owner_term_canary(deriv: Derivation) -> list:
    """Plant EACH listed owner term, in the shapes it takes in real files, and require the tree scan to report it.

    The synthetic canaries in self_test() prove the rule; this proves THIS list. A term the matcher cannot
    find (a character it folds differently, a shape a later boundary rule would drop) is dead, and a dead
    term reads exactly like a clean tree. A failure names the term's ordinal, never the term."""
    failures = []
    for i, term in enumerate(deriv.owner_terms.values(), 1):
        shapes = (f"https://example.com/{term}/repo", f"{term}1", f"user_{term.upper()}_x")
        with tempfile.TemporaryDirectory() as tmp:
            for n, shape in enumerate(shapes):
                Path(tmp, f"f{n}.txt").write_text(shape + "\n", encoding="utf-8")
            probe = Derivation(owner_terms={_owner_key(term): term}, owner_source="overlay").finalize()
            got = scan_tree(tmp, probe)["rules"].get("named-entity/owner-term", 0)
        if got != len(shapes):
            failures.append(f"owner term #{i}: planted in {len(shapes)} shapes, reported in {got}")
    return failures


# ---------------------------------------------------------------- rendering
def _owner_clause(d: dict) -> str:
    """The optional owner-term source, with a DECLARED zero: a count of 0 never reads as a pass by itself."""
    if d["owner_terms"]:
        return f"overlay {d['owner_terms']} sentinel(s), values withheld"
    why = {"absent": "the overlay file is absent", "overlay": "the overlay lists none"}.get(
        d["owner_terms_source"], "the source's seed manifest names no overlay")
    return f"overlay 0 sentinels ({why}: nothing was checked for deployment-local sentinels)"


def _fleet_clause(d: dict) -> str:
    """The fleet manifest's two locations, each stated, with a DECLARED zero when no node was read at either.

    A bare 0 cannot tell a fleet with no manifest from a scan that looked in the wrong place, so a zero says
    so in words (g-115-13036). The locations are named by kind, never by path."""
    def part(label: str, state: str, nodes: int) -> str:
        return {"read": f"{label}: {nodes} node(s)", "absent": f"{label}: no file",
                "unresolved": f"{label}: directory unresolved"}[state]
    clause = (f"{part('source tree', d['fleet_source_state'], d['fleet_nodes_source'])}, "
              f"{part('world', d['fleet_world_state'], d['fleet_nodes_world'])} -> {d['protected_addresses']} address(es)")
    if d["fleet_nodes"]:
        return clause
    return f"{clause} (declared zero: no fleet node was read, so nothing was checked for fleet addresses or qualified host names)"


def render_summary(v: dict) -> str:
    c = v["counts"]
    nonzero = " | ".join(f"{k}: {n}" for k, n in c.items() if n)
    head = (f"[confidentiality-scan] {v['verdict']} -- {sum(c.values())} finding(s) in {v['files_flagged']} file(s), "
            f"{v['files_scanned']} files scanned")
    lines = [head]
    d = v["derivation"]
    if not (d["protected_names"] or d["protected_identifiers"] or d["protected_addresses"] or d["owner_terms"]):
        lines.append("  WARNING: no protected terms were derived from the source registry, fleet manifest or owner "
                     "list; only the shape rules ran")
    lines.append(f"  terms by source: registry {d['registry_entries']} entry(ies) -> {d['protected_names']} name(s), "
                 f"{d['protected_identifiers']} id(s); fleet manifest {_fleet_clause(d)}; {_owner_clause(d)}")
    if nonzero:
        lines.append(f"  {nonzero}")
    for f in v["findings"]:
        loc = f"{f['path']}:{f['line']}" if f["line"] else f["path"]
        lines.append(f"  {loc}  {f['class']}/{f['rule']}  fp={f['fp']}")
    if v["truncated"]:
        lines.append("  (listing capped; counts above are exact)")
    if v["verdict"] == "BLOCKED":
        lines.append("  To clear: remove or redact the flagged content. There is no in-file exemption for these "
                     "classes. A registry deployment whose NAME is framework lore is declared with `public_name: true`"
                     " in its registry entry (core/config/conventions/confidentiality-scan.md). Do not paste this "
                     "listing into a pull request or board post: a path-name or registry-entry path carries the name.")
    return "\n".join(lines)


def render_pr_section(v: dict) -> str:
    c = v["counts"]
    d = v["derivation"]
    checked = ", ".join(CLASS_ORDER[:-1])
    return "\n".join([
        "### Confidentiality scan",
        f"- Verdict: **{v['verdict']}** ({sum(c.values())} finding(s))",
        f"- Scope: {v['files_scanned']} files of the staged tree, bound to tree digest `{v['tree_digest']}`",
        f"- Classes checked: {checked}",
        f"- Derived from the source registry and fleet manifest: {d['protected_names']} name(s), "
        f"{d['protected_identifiers']} resource id(s), {d['protected_addresses']} address(es); "
        f"{d['public_names_declared']} deployment name(s) declared public (values withheld)",
        f"- Fleet manifest, by location: {_fleet_clause(d)}",
        f"- Optional owner-term source: {_owner_clause(d)}",
        f"- Scanner: confidentiality-scan v{v['version']}; no in-file exemption exists for these classes",
    ]) + "\n"


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="confidentiality-scan", add_help=True)
    ap.add_argument("tree", nargs="?", help="the staged destination tree to scan")
    ap.add_argument("--source", default=str(SCRIPT_DIR.parent.parent),
                    help="repo whose registry and fleet manifest define the protected terms (default: this repo)")
    ap.add_argument("--verdict-out")
    ap.add_argument("--pr-body-out")
    ap.add_argument("--max-findings", type=int, default=DEFAULT_MAX_FINDINGS)
    ap.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if not args.self_test and not args.tree:
        ap.error("a tree to scan is required (or --self-test)")
    try:
        failures = self_test()
        if failures:
            print("[confidentiality-scan] COULD-NOT-RUN -- the rules failed their own canaries:", file=sys.stderr)
            for x in failures:
                print(f"  {x}", file=sys.stderr)
            return EXIT_CANNOT
        if args.self_test:
            print(f"[confidentiality-scan] self-test OK ({len(SHAPE_RULES)} shape rules; derived-term, owner-term, fleet-manifest, path and tree canaries)")
            return EXIT_CLEAN
        deriv = derive(args.source)
        failures = owner_term_canary(deriv)
        if failures:
            print("[confidentiality-scan] COULD-NOT-RUN -- a listed owner term failed its own canary:", file=sys.stderr)
            for x in failures:
                print(f"  {x}", file=sys.stderr)
            return EXIT_CANNOT
        verdict = scan_tree(args.tree, deriv, max_findings=args.max_findings, max_file_bytes=args.max_file_bytes)
        if args.verdict_out:
            Path(args.verdict_out).write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
        if args.pr_body_out:
            Path(args.pr_body_out).write_text(render_pr_section(verdict), encoding="utf-8")
        print(render_summary(verdict))
        return EXIT_BLOCKED if verdict["verdict"] == "BLOCKED" else EXIT_CLEAN
    except (DerivationError, ScanError) as e:
        print(f"[confidentiality-scan] COULD-NOT-RUN -- {e}", file=sys.stderr)
        return EXIT_CANNOT
    except Exception as e:  # an unknown failure must not read as a verdict either way
        print(f"[confidentiality-scan] COULD-NOT-RUN -- unexpected {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_CANNOT


if __name__ == "__main__":
    sys.exit(main())
