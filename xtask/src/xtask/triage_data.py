"""Triage classification for inventory entries that no executable rule or guideline covers."""

from __future__ import annotations

from collections.abc import Callable

# Net-new APIs that need receiver type resolution to detect (C4 candidates documented in guidelines).
NEEDS_TYPES: set[str] = {
    "3.8::lib::math_prod_isqrt_dist",
    "3.9::lib::importlib_resources_files",
    "3.10::lib::bisect_key",
    "3.10::lib::statistics_correlation",
    "3.11::lib::hashlib_file_digest",
    "3.11::lib::operator_call",
    "3.12::lib::pathlib_walk",
    "3.13::lib::copy_replace",
    "3.13::lib::os_process_cpu_count",
    "3.14::lib::pathlib_copy_move_info",
    "3.14::lib::heapq_max_public",
    "3.15::lib::math_integer",
    "3.15::lib::re_prefixmatch",
}

# Removed modules whose documented successor is a PyPI distribution.
ECOSYSTEM_PACKAGE: set[str] = {
    "3.12::removed::modules_removed_distutils",
    "3.13::removed::pep594_dead_batteries_removed",
}

# Build-time, platform-specific, C-API, or runtime-internal changes: no source-level idiom.
OUT_OF_SCOPE: set[str] = {
    "3.8::removed::typed_ast_deprecation",
    "3.9::removed::pep620_c_api",
    "3.10::lang::pep647_type_guard",
    "3.11::lang::pep657_fine_grained_locations",
    "3.12::lang::pep695_type_params_lazy",
    "3.12::lang::pep709_comprehension_inlining",
    "3.8::lib::os_add_dll_directory",
    "3.9::lib::signal_pidfd_send_signal",
    "3.13::note::free_threading_experimental",
    "3.13::note::experimental_jit",
    "3.15::note::free_threading_official",
    "3.14::note::functools_partial_descriptor",
}


def classify(entry_id: str, since: str, kind: str, feature: str) -> tuple[str, str]:
    if entry_id in NEEDS_TYPES:
        return (
            "needs-types",
            "stdlib convenience method/wrapper (C4: requires receiver type resolution for sound detection)",
        )
    if entry_id in ECOSYSTEM_PACKAGE or (kind == "removed" and feature.startswith("pep594")):
        return "ecosystem-package", "replacement lives in a third-party distribution on PyPI"
    if entry_id in OUT_OF_SCOPE or kind == "note" or entry_id.startswith("3.8::note::ecosystem"):
        return (
            "out-of-scope",
            "build-time, platform-specific, C-API, or runtime-internal change with no source-level idiom",
        )
    if kind == "removed":
        return (
            "no-old-form",
            "removal / deprecation notice without a single universal legacy idiom (see the removal rules)",
        )
    return (
        "no-old-form",
        "net-new standard library API, language feature, or platform capability (C0: no universal legacy idiom)",
    )


def classifier() -> Callable[[str, str, str, str], tuple[str, str]]:
    return classify
