"""Error taxonomy for every ``*-modernize`` flavor.

Each variant maps to process exit code ``2`` (reserved for CLI/config/VCS/runtime errors),
while exit code ``1`` is reserved strictly for ``--check`` findings.  The CLI entry point
prints ``error: {message}`` to stderr and never propagates a traceback to the user.
"""

from __future__ import annotations

from typing import Any


class ModernizeError(Exception):
    """Base class for all expected (reportable) failures."""

    kind = "error"

    def __init__(self, message: str, *, context: str | None = None) -> None:
        self.context = context
        super().__init__(message)

    def render(self) -> str:
        return f"{self.context}: {self.args[0]}" if self.context else str(self.args[0])


class UsageError(ModernizeError):
    """Invalid CLI arguments or flag combinations."""

    kind = "usage"


class ConfigError(ModernizeError):
    """Invalid or incompatible ``.<tool>.toml`` configuration."""

    kind = "config"


class CatalogError(ModernizeError):
    """Catalog failed to load or is internally inconsistent."""

    kind = "catalog"


class WorkspaceError(ModernizeError):
    """Project discovery failed, a file changed on disk mid-fix, or a fix was rolled back."""

    kind = "workspace"


class VcsError(ModernizeError):
    """``git`` / ``jj`` invocation failed or a diff could not be resolved."""

    kind = "vcs"


class IoError(ModernizeError):
    """I/O failure with the operation that was being attempted."""

    kind = "io"

    def __init__(self, context: str, source: BaseException | None = None) -> None:
        self.source = source
        detail = f"{context}: {source}" if source is not None else context
        super().__init__(detail, context=context)


def io_error(context: str, source: BaseException | None = None) -> IoError:
    return IoError(context, source)


def unexpected(label: str, exc: BaseException, **details: Any) -> ModernizeError:
    """Wrap an unexpected exception so the run summary can report it without a traceback."""
    extra = " ".join(f"{k}={v!r}" for k, v in details.items())
    tail = f" ({extra})" if extra else ""
    return WorkspaceError(f"unexpected {label} failure: {exc!r}{tail}")
