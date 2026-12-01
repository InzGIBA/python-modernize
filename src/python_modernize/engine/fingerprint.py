"""Stable finding fingerprints (``FingerprintV1`` of the family).

A fingerprint identifies *the idiom at a site*, not its exact text: it is SHA-256 (first
8 bytes, 16 hex chars) over length-prefixed ``("v1", rule_id, package_name,
package-relative path, scope_chain, structural_sketch, local_ordinal)``.  Because the
structural sketch alpha-normalizes local variable names and erases string literals, a
fingerprint survives variable renames, reformatting, log statements inserted above the
site, and edits to neighboring lines — while changing when the idiom itself changes, which
is exactly what ``[[keep-entry]] fingerprint = ...`` baselines need to detect stale
suppressions.
"""

from __future__ import annotations

import hashlib
import struct

FINGERPRINT_HEX_LEN = 16
SHORT_HEX_LEN = 8


def _feed(h, text: str) -> None:
    data = text.encode("utf-8")
    h.update(struct.pack(">I", len(data)))
    h.update(data)


def fingerprint_v1(
    rule_id: str,
    package_name: str,
    pkg_rel_path: str,
    scope_chain: str,
    structural_sketch: str,
    local_ordinal: int,
) -> str:
    h = hashlib.sha256()
    _feed(h, "v1")
    _feed(h, rule_id)
    _feed(h, package_name)
    normalized = pkg_rel_path.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    _feed(h, normalized.lstrip("/") if normalized.startswith("/") else normalized)
    _feed(h, scope_chain)
    _feed(h, structural_sketch)
    h.update(struct.pack(">I", local_ordinal & 0xFFFFFFFF))
    return h.hexdigest()[:FINGERPRINT_HEX_LEN]


def short_hex(fingerprint: str) -> str:
    return fingerprint[:SHORT_HEX_LEN]


def is_hex_fingerprint(text: str) -> bool:
    return 8 <= len(text) <= 16 and all(c in "0123456789abcdefABCDEF" for c in text)
