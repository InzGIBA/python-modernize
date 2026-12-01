"""Transactional ``--fix`` (``fix.rs`` of the family): apply, verify, roll back.

Opt-in and conservative by construction:

1. a clean Git working tree is required (``--allow-dirty`` opts out) so a botched fix is
   always recoverable with ``git checkout``;
2. only ``MachineApplicable`` findings are eligible (``--allow-maybe-incorrect`` widens
   this), overlapping edits are deferred leaf-first and resolved in up to four passes;
3. every edit is re-validated against the bytes on disk (``matched_text`` must still be
   there), spliced in reverse order, and written atomically through a temp file + rename;
4. with ``--verify``, the verification command runs after editing and *all* files are
   restored byte-for-byte when it fails (default: syntax-check the changed files with the
   running interpreter; ``--verify-cmd`` runs the project's own test suite instead).
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from python_modernize.engine.errors import IoError, UsageError, VcsError, WorkspaceError, io_error
from python_modernize.engine.scan import Finding, decode_source, encode_source
from python_modernize.engine.vcs import is_clean_worktree

MAX_FIX_PASSES = 4


@dataclass(frozen=True, slots=True)
class FixOptions:
    allow_maybe_incorrect: bool = False
    dry_run: bool = False
    allow_dirty: bool = False
    verify: bool = False
    verify_cmd: tuple[str, ...] | None = None
    has_limit: bool = False
    has_diff: bool = False
    narrowed: bool = False


@dataclass(slots=True)
class FixOutcome:
    applied: int = 0
    files: int = 0
    rules: set[str] = field(default_factory=set)
    skipped_maybe: int = 0
    skipped_diagnostic: int = 0
    deferred_remaining: int = 0
    verified: str | None = None
    dry_run_lines: dict[str, int] = field(default_factory=dict)  # rel_path -> fix count
    passes: int = 1
    deferred_files: set[Path] = field(default_factory=set)
    touched: set[Path] = field(default_factory=set)


def run_fix_mode(
    *,
    project_root: Path,
    vcs_root: Path | None,
    findings: Sequence[Finding],
    opts: FixOptions,
    rescan=lambda deferred: [],  # type: ignore[assignment]
    out=print,  # type: ignore[assignment]
) -> FixOutcome:
    outcome = FixOutcome()
    guard = (
        not opts.dry_run
        and not opts.allow_dirty
        and vcs_root is not None
        and (vcs_root / ".git").exists()
    )
    if guard and not is_clean_worktree(vcs_root):
        raise VcsError(
            "refusing to run `--fix` on a dirty Git working tree (commit or stash changes, or pass `--allow-dirty`)"
        )

    canon_root = project_root.resolve()
    originals: dict[Path, bytes] = {}
    deferred_files: set[Path] = set()
    pass_findings = list(findings)
    touched: set[Path] = set()

    for pass_no in range(1, MAX_FIX_PASSES + 1):
        pass_outcome, pass_deferred = _apply_pass(
            project_root, canon_root, pass_findings, originals, opts, count_skipped=(pass_no == 1)
        )
        outcome.applied += pass_outcome.applied
        outcome.files += pass_outcome.files
        outcome.rules |= pass_outcome.rules
        outcome.skipped_maybe += pass_outcome.skipped_maybe
        outcome.skipped_diagnostic += pass_outcome.skipped_diagnostic
        outcome.deferred_remaining = len(pass_deferred)  # what the *last* pass could not place
        for rel, count in pass_outcome.dry_run_lines.items():
            outcome.dry_run_lines[rel] = outcome.dry_run_lines.get(rel, 0) + count
        deferred_files |= pass_outcome.deferred_files
        touched |= pass_outcome.touched
        outcome.passes = pass_no
        if opts.dry_run or opts.has_limit or opts.has_diff or opts.narrowed or not deferred_files:
            break
        # Re-scan only the deferred files so edits that were nested inside others unlock.
        pass_findings = rescan(deferred_files)
        deferred_files = set()
        if not pass_findings:
            break

    if opts.verify and not opts.dry_run and originals:
        cmd = opts.verify_cmd or ("__syntax__",)
        if cmd[0] == "__syntax__":
            failures = _syntax_check(sorted(touched))
            label = f"syntax check of {len(touched)} file(s) passed"
            if failures:
                _rollback(originals)
                raise WorkspaceError(
                    f"`--verify` failed (syntax check of {len(touched)} file(s)); rolled back {len(originals)} modified file(s):\n"
                    + "\n".join(failures[:25])
                )
        else:
            status_text, failures = _run_verify(cmd, project_root)
            if failures:
                _rollback(originals)
                raise WorkspaceError(
                    f"`--verify` failed ({status_text}); rolled back {len(originals)} modified file(s):\n"
                    + "\n".join(failures[:25])
                )
        outcome.verified = label if cmd[0] == "__syntax__" else f"{status_text} (passed)"

    _summary(outcome, opts, out)
    return outcome


def _apply_pass(
    project_root: Path,
    canon_root: Path,
    findings: Sequence[Finding],
    originals: dict[Path, bytes],
    opts: FixOptions,
    *,
    count_skipped: bool,
) -> tuple[FixOutcome, set[Path]]:
    outcome = FixOutcome()
    eligible: list[Finding] = []
    for f in findings:
        if not f.edits:
            if count_skipped:
                outcome.skipped_diagnostic += 1
            continue
        if f.applicability == "MachineApplicable" or (
            opts.allow_maybe_incorrect and f.applicability == "MaybeIncorrect"
        ):
            eligible.append(f)
        elif f.applicability == "MaybeIncorrect":
            if count_skipped:
                outcome.skipped_maybe += 1
        elif count_skipped:
            outcome.skipped_diagnostic += 1
    # Leaf-first ordering so nested edits are considered before the expressions containing them.
    order = sorted(
        range(len(eligible)),
        key=lambda i: (
            eligible[i].rel_path,
            eligible[i].applicability_rank,
            eligible[i].end - eligible[i].start,
            eligible[i].start,
            i,
        ),
    )
    accepted: dict[str, list[tuple[int, int]]] = {}
    chosen: list[Finding] = []
    deferred_files: set[Path] = set()
    for i in order:
        f = eligible[i]
        ranges = [(e[0], e[1]) for e in f.edits]
        if any(_overlaps(r, existing) for r in ranges for existing in accepted.get(f.rel_path, [])):
            deferred_files.add(project_root / f.rel_path)
            continue
        accepted.setdefault(f.rel_path, []).extend(ranges)
        chosen.append(f)
    by_file: dict[str, list[Finding]] = {}
    for f in chosen:
        by_file.setdefault(f.rel_path, []).append(f)
    outcome.deferred_files = deferred_files
    for rel, items in sorted(by_file.items()):
        disk = project_root / rel
        try:
            canon = disk.resolve()
        except OSError as exc:
            raise UsageError(f"failed to resolve `{disk}`: {exc}") from exc
        if canon != canon_root and canon_root not in canon.parents:
            raise UsageError(
                f"refusing to modify `{disk}` because canonical path `{canon}` escapes workspace root `{canon_root}`"
            )
        if disk.is_symlink() and disk.resolve() != disk:
            raise UsageError(f"refusing to modify symlink `{disk}`; edit the real file instead")
        try:
            raw = disk.read_bytes()
        except OSError as exc:
            raise io_error(f"failed to read `{disk}`", exc) from exc
        try:
            text, _ = decode_source(raw)
        except (UnicodeDecodeError, LookupError, SyntaxError, ValueError) as exc:
            raise UsageError(f"refusing to modify non-UTF-8 file `{disk}`: {exc}") from exc
        edits = sorted(
            (e for f in items for e in f.edits), key=lambda e: (e[0], e[1]), reverse=True
        )
        last_start = len(text) + 1
        for start, end, _content, _label in edits:
            if not (0 <= start <= end <= len(text)):
                raise WorkspaceError(
                    f"refusing to apply invalid byte range {start}..{end} in `{rel}`"
                )
            if end > last_start:
                raise WorkspaceError(
                    f"refusing to apply overlapping range {start}..{end} in `{rel}`"
                )
            last_start = start
        for f in items:
            if text[f.start : f.end] != f.matched_text:
                raise WorkspaceError(
                    f"file `{rel}` changed on disk since scan (expected `{f.matched_text[:60]}` at {f.start}..{f.end})"
                )
        new_text = text
        for start, end, content, _label in edits:
            new_text = new_text[:start] + content + new_text[end:]
        outcome.applied += len(items)
        outcome.rules.update(f.rule_id for f in items)
        if not opts.dry_run:
            try:
                _atomic_write(disk, encode_source(raw, new_text))
            except OSError as exc:
                _rollback(originals)
                raise io_error(
                    f"failed to write `{disk}` (rolled back {len(originals)} file(s))", exc
                ) from exc
            originals.setdefault(disk, raw)
        outcome.dry_run_lines[rel] = len(items)
        outcome.touched.add(disk)
    outcome.files = len(by_file)
    return outcome, deferred_files


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    fd, tmp = tempfile.mkstemp(
        prefix=f".{path.name}.python-modernize.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _rollback(originals: dict[Path, bytes]) -> None:
    for path, raw in originals.items():
        with contextlib.suppress(OSError):
            _atomic_write(path, raw)


def _syntax_check(paths: Sequence[Path]) -> list[str]:
    """Verify each touched file still parses with the running interpreter; returns failure descriptions."""
    failures: list[str] = []
    for path in paths:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            failures.append(f"{path}: {exc}")
            continue
        if path.suffix == ".toml":
            import tomllib

            try:
                tomllib.loads(raw.decode("utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
                failures.append(f"{path}: {exc}")
            continue
        if path.suffix not in (".py", ".pyi"):
            continue
        try:
            compile(raw, str(path), "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            location = (
                f"{path}:{getattr(exc, 'lineno', 0)}" if isinstance(exc, SyntaxError) else str(path)
            )
            failures.append(f"{location}: {getattr(exc, 'msg', exc)}")
    return failures


def _run_verify(cmd: tuple[str, ...], cwd: Path) -> tuple[str, list[str]]:
    try:
        proc = subprocess.run(list(cmd), cwd=str(cwd), capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise IoError(f"verify command `{cmd[0]}` not found: {exc}") from exc
    status_text = f"`{' '.join(cmd)}` exited with {proc.returncode}"
    if proc.returncode == 0:
        return status_text, []
    tail = (proc.stderr or proc.stdout or "").splitlines()[-25:]
    return status_text, [*tail, f"(command exited with status {proc.returncode})"]


def _summary(outcome: FixOutcome, opts: FixOptions, out) -> None:
    if outcome.applied == 0:
        out("dry-run: no applicable fixes" if opts.dry_run else "no applicable fixes")
        return
    prefix = "dry-run: would apply" if opts.dry_run else "applied"
    parts = [
        f"{prefix} {outcome.applied} {_plural(outcome.applied, 'fix')} across {outcome.files} {_plural(outcome.files, 'file')} "
        f"({len(outcome.rules)} {_plural(len(outcome.rules), 'rule')})"
    ]
    if outcome.passes > 1 and not opts.dry_run:
        parts.append(f" in {outcome.passes} passes")
    skipped: list[str] = []
    if outcome.skipped_maybe:
        skipped.append(f"{outcome.skipped_maybe} maybe-incorrect (pass --allow-maybe-incorrect)")
    if outcome.skipped_diagnostic:
        skipped.append(f"{outcome.skipped_diagnostic} diagnostic-only")
    line = "".join(parts)
    if skipped:
        line += "; skipped " + ", ".join(skipped)
    if outcome.deferred_remaining:
        line += f"; {outcome.deferred_remaining} deferred overlapping {_plural(outcome.deferred_remaining, 'edit')} remaining"
    if outcome.verified:
        line += f"; verified: {outcome.verified}"
    out(line)
    if opts.dry_run:
        for rel in sorted(outcome.dry_run_lines):
            out(
                f"  {rel}: {outcome.dry_run_lines[rel]} {_plural(outcome.dry_run_lines[rel], 'fix')}"
            )


def _plural(n: int, word: str) -> str:
    if n == 1:
        return word
    return word + ("es" if word.endswith(("s", "x", "z", "ch", "sh")) else "s")
