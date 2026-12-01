"""VCS diff resolution (``vcs.rs`` of the family): read-only, lock-free, never mutates ``.git``.

``--diff`` scopes a scan to changed lines:

* bare ``--diff``          -> working tree (staged + unstaged + untracked) vs ``HEAD``
* ``--diff <rev>``         -> ``merge-base(<rev>, HEAD)`` vs working tree (branch diff + uncommitted)
* ``--diff <a>...<b>`` / ``<a>..<b>`` -> commit range only
* ``--diff -``             -> a unified patch read from stdin (any context level)

Every ``git`` call runs with ``GIT_OPTIONAL_LOCKS=0`` and ``--no-optional-locks`` so the
index is never refreshed or rewritten.  Jujutsu workspaces (``.jj``) are supported with
``jj diff --from fork_point(<rev> | @) --to @ --git --context 0``.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from python_modernize.engine.errors import VcsError

DiffKind = Literal["working-tree", "revision", "stdin"]


@dataclass(frozen=True, slots=True)
class DiffSpec:
    kind: DiffKind
    revision: str | None = None
    text: str | None = None

    @classmethod
    def working_tree(cls) -> DiffSpec:
        return cls("working-tree")

    @classmethod
    def at(cls, rev: str) -> DiffSpec:
        return cls("revision", rev)

    @classmethod
    def stdin(cls, text: str) -> DiffSpec:
        return cls("stdin", None, text)


@dataclass(slots=True)
class ChangedLines:
    """Inclusive 1-based line ranges on the *new* side of a diff, or *all* lines."""

    ranges: list[tuple[int, int]] = field(default_factory=list)
    all: bool = False
    is_new: bool = False
    is_deleted: bool = False

    def add(self, start: int, end: int) -> None:
        self.ranges.append((start, end))

    def finalize(self) -> None:
        self.ranges.sort()
        merged: list[tuple[int, int]] = []
        for start, end in self.ranges:
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        self.ranges = merged

    def matches(self, start_line: int, end_line: int) -> bool:
        if self.all:
            return True
        return any(s <= end_line and start_line <= e for s, e in self.ranges)


@dataclass(slots=True)
class ResolvedDiff:
    workspace_root: Path
    changed: dict[str, ChangedLines]  # workspace-relative posix path -> changed lines
    untracked: set[str] = field(default_factory=set)

    def build_scan_scope(self, cli_paths: list[Path]) -> tuple[list[Path], bool]:
        """Exhaustive path allowlist for the scanner (always exhaustive, even when empty)."""
        paths: list[Path] = []
        for rel in self.changed:
            path = (self.workspace_root / rel).resolve()
            if not path.exists():
                continue
            if cli_paths and not any(
                path == cp or cp in path.parents or path in cp.parents for cp in cli_paths
            ):
                continue
            paths.append(path)
        return paths, True

    def matches_finding(self, rel_path: str, start_line: int, end_line: int) -> bool:
        lines = self.changed.get(rel_path)
        return lines is not None and not lines.is_deleted and lines.matches(start_line, end_line)

    def touches(self, rel_path: str, start_line: int, end_line: int) -> bool:
        return self.matches_finding(rel_path, start_line, end_line)


@dataclass(frozen=True, slots=True)
class VcsOptions:
    git_bin: str | None = None
    jj_bin: str | None = None
    cwd: Path | None = None


class _HunkParser:
    """Unified diff parser for ``-U0`` and context-bearing patches."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: dict[str, ChangedLines] = {}
        self._current: ChangedLines | None = None
        self._new_path: str | None = None
        self._old_path: str | None = None
        self._is_new = False
        self._is_deleted = False
        self._has_hunks = False
        self._new_line = 0
        self._rem_new = 0
        self._rem_old = 0

    def feed(self, text: str) -> dict[str, ChangedLines]:
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("diff --git"):
                self._flush()
                self._current = ChangedLines()
                m = re.match(r'diff --git (?:"?a/(.*?)"?) (?:"?b/(.*?)"?)$', line)
                if m:
                    self._old_path = _unquote(m.group(1))
                    self._new_path = _unquote(m.group(2))
                i += 1
                continue
            if line.startswith("--- "):
                if self._current is None:
                    self._current = ChangedLines()
                p = line[4:].split("\t")[0].strip()
                if p != "/dev/null":
                    self._old_path = _unquote(p[2:] if p.startswith(("a/", "b/")) else p)
                i += 1
                continue
            if line.startswith("+++ "):
                if self._current is None:
                    self._current = ChangedLines()
                p = line[4:].split("\t")[0].strip()
                if p == "/dev/null":
                    self._is_deleted = True
                else:
                    self._new_path = _unquote(p[2:] if p.startswith(("a/", "b/")) else p)
                i += 1
                continue
            if line.startswith("rename from"):
                self._old_path = line[len("rename from ") :].strip()
            elif line.startswith("rename to"):
                self._new_path = _unquote(line[len("rename to ") :].strip())
            elif line.startswith("new file mode"):
                self._is_new = True
            elif line.startswith("deleted file mode"):
                self._is_deleted = True
            elif line.startswith("@@"):
                m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
                if m and self._current is not None:
                    int(m.group(1))
                    old_count = int(m.group(2)) if m.group(2) is not None else 1
                    new_start = int(m.group(3))
                    new_count = int(m.group(4)) if m.group(4) is not None else 1
                    self._has_hunks = True
                    self._new_line = new_start
                    self._rem_new, self._rem_old = new_count, old_count
                    if new_count == 0 and new_start > 0:
                        pass  # pure deletion: no new-side lines
                    elif new_count > 0 and old_count == 0 and new_start == 0:
                        self._current.add(1, new_count)
                        self._new_line = 1
                        self._rem_new = 0
            elif line.startswith("\\ No newline at end of file"):
                pass
            elif self._current is not None and (
                line.startswith("+") or line.startswith("-") or line.startswith(" ")
            ):
                tag, _rem = line[0], None
                if tag == "+":
                    if self._rem_new > 0:
                        self._current.add(self._new_line, self._new_line)
                        self._new_line += 1
                        self._rem_new -= 1
                elif tag == "-":
                    self._rem_old -= 1
                else:
                    if line == "" or self._rem_new > 0:
                        self._new_line += 1
                        self._rem_new -= 1
                        self._rem_old -= 1
            i += 1
        self._flush()
        return self.files

    def _flush(self) -> None:
        cur = self._current
        if cur is None:
            self._reset_paths()
            return
        path = self._new_path or self._old_path
        if path is None:
            self._current = None
            self._reset_paths()
            return
        path = path.replace("\\", "/")
        cur.is_new = self._is_new
        cur.is_deleted = self._is_deleted
        if self._is_deleted:
            cur.all = False
            cur.ranges = []
        elif self._is_new and not self._has_hunks:
            cur.all = True
        cur.finalize()
        self.files.setdefault(path, ChangedLines()).ranges.extend(cur.ranges)
        target = self.files[path]
        target.all = target.all or cur.all
        target.is_new = target.is_new or cur.is_new
        target.is_deleted = cur.is_deleted
        target.finalize()
        self._current = None
        self._reset_paths()

    def _reset_paths(self) -> None:
        self._new_path = self._old_path = None
        self._is_new = self._is_deleted = False
        self._has_hunks = False


def parse_unified_diff(text: str, workspace_root: Path | None = None) -> dict[str, ChangedLines]:
    return _HunkParser(workspace_root or Path(".")).feed(text)


def _unquote(path: str) -> str:
    if path.startswith('"') and path.endswith('"'):
        body = path[1:-1]
        return re.sub(
            r"\\(?:([nrt\\\"\"])|(\d{3}))",
            lambda m: (
                {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}.get(m.group(1), "")
                if m.group(1)
                else chr(int(m.group(2)))
            ),
            body,
        )
    return path


# ----------------------------------------------------------------------------------------
# Backends
# ----------------------------------------------------------------------------------------


def _run(
    cmd: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    full_env = dict(os.environ)
    full_env["GIT_OPTIONAL_LOCKS"] = "0"
    if env:
        full_env.update(env)
    try:
        return subprocess.run(
            cmd, cwd=str(cwd), capture_output=True, text=True, env=full_env, check=False
        )
    except FileNotFoundError as exc:
        raise VcsError(f"required command `{cmd[0]}` not found in PATH") from exc
    except OSError as exc:
        raise VcsError(f"failed to run `{cmd[0]}`: {exc}") from exc


def find_vcs_root(start: Path) -> Path | None:
    for cur in (start, *start.parents):
        if (cur / ".jj").is_dir() or (cur / ".git").exists():
            return cur
    return None


def resolve_diff(
    workspace_root: Path, spec: DiffSpec, opts: VcsOptions | None = None
) -> ResolvedDiff:
    opts = opts or VcsOptions()
    if spec.kind == "stdin":
        changed = parse_unified_diff(spec.text or "", workspace_root)
        changed = {rel: lines for rel, lines in changed.items() if not Path(rel).is_absolute()}
        return ResolvedDiff(workspace_root, changed)
    vcs_root = find_vcs_root(workspace_root)
    if vcs_root is None:
        raise VcsError(
            f"`--diff` requires a Git or Jujutsu repository; none found above `{workspace_root}`"
        )
    git_bin = opts.git_bin or os.environ.get("PYTHON_MODERNIZE_GIT_BIN", "git")
    jj_bin = opts.jj_bin or os.environ.get("PYTHON_MODERNIZE_JJ_BIN", "jj")
    use_jj = (vcs_root / ".jj").is_dir()
    if use_jj:
        probe = _run([jj_bin, "--version"], vcs_root)
        if probe.returncode == 0:
            return _resolve_jj(workspace_root, vcs_root, spec, jj_bin)
        if not (vcs_root / ".git").exists():
            raise VcsError(
                f"`jj` is not runnable ({probe.stderr.strip()}); install Jujutsu or use a Git checkout"
            )
    return _resolve_git(workspace_root, vcs_root, spec, git_bin)


def _git(vcs_root: Path, git_bin: str, *args: str) -> str:
    proc = _run([git_bin, "--no-optional-locks", "-c", "core.quotepath=false", *args], vcs_root)
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        shallow = _run([git_bin, "rev-parse", "--is-shallow-repository"], vcs_root)
        if shallow.returncode == 0 and shallow.stdout.strip() == "true":
            raise VcsError(
                f"git failed in shallow clone: {stderr}; fetch full history (`fetch-depth: 0` or `git fetch --unshallow`)"
            )
        raise VcsError(f"git {' '.join(args)} failed: {stderr}")
    return proc.stdout


def _resolve_git(
    workspace_root: Path, vcs_root: Path, spec: DiffSpec, git_bin: str
) -> ResolvedDiff:
    include_untracked = True
    if spec.kind == "working-tree" or spec.revision in (None, "", "HEAD"):
        _git(vcs_root, git_bin, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        target = "HEAD"
    else:
        rev = spec.revision
        if rev.startswith("-") and rev != "-":
            raise VcsError(f"invalid `--diff` revision `{rev}`")
        if "..." in rev or ".." in rev:
            left, right = re.split(r"\.{2,3}", rev, maxsplit=1)
            _git(vcs_root, git_bin, "rev-parse", "--verify", "--quiet", f"{left}^{{commit}}")
            _git(vcs_root, git_bin, "rev-parse", "--verify", "--quiet", f"{right}^{{commit}}")
            if "..." in rev:
                _git(vcs_root, git_bin, "merge-base", left, right)
            target = rev
            include_untracked = False
        else:
            _git(vcs_root, git_bin, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
            _git(vcs_root, git_bin, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
            base = _git(vcs_root, git_bin, "merge-base", rev, "HEAD").strip()
            target = base
    out = _git(
        vcs_root,
        git_bin,
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "-U0",
        target,
        "--",
    )
    changed = _rebase(parse_unified_diff(out), vcs_root, workspace_root)
    untracked: set[str] = set()
    if include_untracked:
        listing = _git(vcs_root, git_bin, "ls-files", "--others", "--exclude-standard", "-z")
        for entry in listing.split("\0"):
            if not entry:
                continue
            path = (vcs_root / entry).resolve()
            try:
                rel = path.relative_to(workspace_root.resolve()).as_posix()
            except ValueError:
                continue
            if (workspace_root / rel).is_file():
                changed[rel] = ChangedLines(all=True, is_new=True)
                untracked.add(rel)
    return ResolvedDiff(workspace_root, changed, untracked)


def _rebase(
    files: dict[str, ChangedLines], vcs_root: Path, workspace_root: Path
) -> dict[str, ChangedLines]:
    out: dict[str, ChangedLines] = {}
    for rel, lines in files.items():
        path = (vcs_root / rel).resolve()
        try:
            new_rel = path.relative_to(workspace_root.resolve()).as_posix()
        except ValueError:
            continue  # outside the project root: not ours to scan
        out[new_rel] = lines
    return out


def _resolve_jj(workspace_root: Path, vcs_root: Path, spec: DiffSpec, jj_bin: str) -> ResolvedDiff:
    from_rev = (
        "@-"
        if spec.kind == "working-tree" or not spec.revision
        else f"fork_point({spec.revision} | @)"
    )
    base = [jj_bin, "--repository", str(vcs_root), "--no-pager", "--color=never"]
    if os.environ.get("PYTHON_MODERNIZE_JJ_IGNORE_WORKING_COPY", "").lower() in ("1", "true"):
        base.append("--ignore-working-copy")
    proc = _run(
        [*base, "diff", "--from", from_rev, "--to", "@", "--git", "--context", "0"], vcs_root
    )
    if (
        proc.returncode != 0
        and "--ignore-working-copy" not in base
        and any(
            token in proc.stderr.lower()
            for token in ("read-only", "permission denied", "working copy", "snapshot")
        )
    ):
        base.append("--ignore-working-copy")
        proc = _run(
            [*base, "diff", "--from", from_rev, "--to", "@", "--git", "--context", "0"], vcs_root
        )
    if proc.returncode != 0:
        raise VcsError(f"jj diff failed: {proc.stderr.strip()}")
    return ResolvedDiff(
        workspace_root, _rebase(parse_unified_diff(proc.stdout), vcs_root, workspace_root)
    )


def is_clean_worktree(vcs_root: Path, git_bin: str | None = None) -> bool:
    git_bin = git_bin or os.environ.get("PYTHON_MODERNIZE_GIT_BIN", "git")
    proc = _run([git_bin, "--no-optional-locks", "status", "--porcelain"], vcs_root)
    if proc.returncode != 0:
        raise VcsError(f"`git status --porcelain` failed before --fix: {proc.stderr.strip()}")
    return proc.stdout.strip() == ""


Resolver = Callable[[Path, DiffSpec], ResolvedDiff]
