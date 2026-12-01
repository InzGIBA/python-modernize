"""Suggestion SDK (the ``sugg.rs`` of the family): safe text edits, symbol rewrites, sketches.

Rules never hand-assemble byte ranges for imports.  Instead they ask :func:`plan_symbol_rewrite`
*"how do I spell ``functools.cache`` at these usage sites, and what import maintenance does
that imply?"* — the planner understands ``import functools as ft``, ``from functools import
lru_cache``, aliased from-imports, partial rewrites, and builtin targets, and returns a
spelling plus deferred :class:`~python_modernize.engine.rule.ImportFix` items that the engine
materializes only when every reference to the old binding is actually rewritten.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from python_modernize.engine.astutil import Span, dotted_name
from python_modernize.engine.context import FileContext, Tri
from python_modernize.engine.rule import Edit, ImportFix, Suggestion
from python_modernize.engine.scopes import Binding

# ----------------------------------------------------------------------------------------
# Simple edits & snippets
# ----------------------------------------------------------------------------------------


def range_edit(start: int, end: int, content: str, label: str = "") -> Edit:
    return Edit(start, end, content, label)


def node_edit(ctx: FileContext, node: ast.AST, content: str, label: str = "") -> Edit:
    span = ctx.span(node)
    return Edit(span.start.offset, span.end.offset, content, label)


def unparse(node: ast.AST) -> str:
    return ast.unparse(node)


def parens_if_needed(text: str) -> str:
    """Wrap ``text`` in parentheses unless it is an atomic name / literal / call / attribute."""
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return text
    value = tree.body
    return (
        text
        if isinstance(value, (ast.Name, ast.Attribute, ast.Call, ast.Constant, ast.Subscript))
        else f"({text})"
    )


def parses_as(text: str, kind: Literal["expr", "stmts", "module"]) -> bool:
    """Two-step replacement validation: does the snippet parse on its own?"""
    try:
        if kind == "expr":
            ast.parse(f"({text}\n)", mode="eval")
        elif kind == "stmts":
            ast.parse(text if text.endswith("\n") else text + "\n", mode="exec")
        else:
            ast.parse(text, mode="exec")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


# ----------------------------------------------------------------------------------------
# Structural sketch (fingerprint input) — alpha-normalizes local names, erases strings
# ----------------------------------------------------------------------------------------

_NORMALIZE_TYPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


def structural_sketch(ctx: FileContext, node: ast.AST) -> str:
    """A stable description of the matched idiom that survives renames and neighboring edits.

    String literals become ``"STR"``; names that resolve to *local* bindings (variables,
    parameters) are alpha-renamed to ``v0``, ``v1`` in first-appearance order; attribute
    names, keyword arguments, imported names, and direct callees are kept verbatim, so
    ``lru_cache(maxsize=None)`` and ``lru_cache(maxsize=size)`` share a sketch while
    ``lru_cache(maxsize=None)`` and ``cache(maxsize=None)`` do not.
    """
    try:
        clone = copy.deepcopy(node)
    except Exception:
        return type(node).__name__
    local_names = _local_names(ctx, node)
    callees = {id(sub.func) for sub in ast.walk(clone) if isinstance(sub, ast.Call)}
    names: dict[str, str] = {}
    for sub in ast.walk(clone):
        if isinstance(sub, ast.Name) and sub.id in local_names and id(sub) not in callees:
            new = names.get(sub.id)
            if new is None:
                new = f"v{len(names)}"
                names[sub.id] = new
            sub.id = new
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, (str, bytes)):
            sub.value = "STR" if isinstance(sub.value, str) else b"STR"
    try:
        return ast.unparse(clone)
    except Exception:
        return type(node).__name__


def _local_names(ctx: FileContext, node: ast.AST) -> set[str]:
    """Names inside ``node`` that resolve to local bindings (variables, parameters, local defs)."""
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            binding = ctx.resolver.lookup(sub, sub.id)
            if binding is not None and binding.kind == "local":
                out.add(sub.id)
    return out


# ----------------------------------------------------------------------------------------
# Symbol rewrite planning
# ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SymbolPlan:
    """How to spell a rewritten symbol at usage sites plus the import maintenance it implies."""

    spelling: str
    import_fixes: tuple[ImportFix, ...]
    usage_untouched: bool = False  # aliased from-import renamed in place; usages keep the alias


def covered(
    ctx: FileContext, refs: Sequence[ast.AST], rewritten: Sequence[ast.AST]
) -> list[ast.AST]:
    """References whose span lies inside one of the ``rewritten`` nodes."""
    spans = [ctx.span(n) for n in rewritten]
    return [r for r in refs if any(s.contains(ctx.span(r)) for s in spans)]


def plan_symbol_rewrite(
    ctx: FileContext,
    binding: Binding,
    *,
    target: str,
    rewritten: Sequence[ast.AST],
) -> SymbolPlan | None:
    """Plan the rewrite of every reference to ``binding`` (covered by ``rewritten``) to ``target``.

    ``target`` is a fully-qualified dotted path (``"functools.cache"``) or a bare builtin
    name (``"list"``).  Returns ``None`` when no safe plan exists (e.g. the needed module
    name is already bound to something else in scope).
    """
    if binding.kind not in ("import", "from-import"):
        return None
    refs = ctx.references(binding, binding.name)
    done = covered(ctx, refs, rewritten)
    all_covered = len(done) == len(refs)
    target_module, _, target_leaf = target.rpartition(".")

    if binding.kind == "import":
        module = binding.module or ""
        if target_module and (target == module or target.startswith(module + ".")):
            # Same module (``import functools`` / ``import datetime``): keep the local alias.
            return SymbolPlan(binding.name + target[len(module) :], ())
        if not target_module:
            return SymbolPlan(
                target_leaf, ()
            )  # builtin target; the module import may serve other names
        # A different module (``typing.Mapping`` -> ``collections.abc.Mapping``): spell it qualified.
        plan = plan_new_symbol(ctx, target, at=done[0] if done else None)
        if plan is None:
            return None
        if all_covered and binding.name in {r.id for r in refs}:
            plan = SymbolPlan(
                plan.spelling, (*plan.import_fixes, ImportFix(binding, binding.name, "remove"))
            )
        return plan

    if not target_module:  # builtin target: ``from typing import List`` -> ``list``
        fixes = [ImportFix(binding, binding.name, "remove")] if all_covered else []
        return SymbolPlan(target_leaf, tuple(fixes))

    module = ctx.resolver.absolute_module(binding)
    if module == target_module and all_covered:
        if binding.attr != binding.name:  # ``from functools import lru_cache as cached``
            return SymbolPlan(
                binding.name,
                (ImportFix(binding, binding.name, "rename", new_attr=target_leaf),),
                True,
            )
        if _leaf_unshadowed(ctx, done, target_leaf, binding):
            return SymbolPlan(
                target_leaf, (ImportFix(binding, binding.name, "rename", new_attr=target_leaf),)
            )
    return _qualified_plan(ctx, binding, target, target_module, target_leaf, all_covered, done)


def plan_new_symbol(ctx: FileContext, target: str, at: ast.AST | None = None) -> SymbolPlan | None:
    """Spelling for a symbol that is not imported yet: fully qualified plus ``import <module>``.

    Returns ``None`` when the module's root name is already bound to something else at ``at``
    (e.g. a local variable named ``asyncio``), which would make the qualified spelling wrong.
    """
    target_module, _, target_leaf = target.rpartition(".")
    if not target_module:
        return SymbolPlan(target_leaf, ())
    root = target_module.split(".", 1)[0]
    if at is not None:
        existing = ctx.resolver.lookup(at, root)
        if existing is not None and not (
            existing.kind == "import"
            and (
                existing.module == target_module
                or target_module.startswith((existing.module or "") + ".")
            )
        ):
            return None
    dummy = Binding(root, "import", module=target_module, node=None)
    return SymbolPlan(
        f"{target_module}.{target_leaf}",
        (ImportFix(dummy, root, "add_import", module=target_module),),
    )


def _leaf_unshadowed(
    ctx: FileContext, refs: Sequence[ast.AST], leaf: str, binding: Binding
) -> bool:
    for ref in refs:
        other = ctx.resolver.lookup(ref, leaf)
        if other is not None and other is not binding:
            return False
    return True


def _qualified_plan(
    ctx: FileContext,
    binding: Binding,
    target: str,
    target_module: str,
    target_leaf: str,
    all_covered: bool,
    done: Sequence[ast.AST],
) -> SymbolPlan | None:
    if not target_module:
        return None
    at = done[0] if done else None
    root = target_module.split(".", 1)[0]
    root_binding = ctx.resolver.lookup(at, root) if at is not None else None
    fixes: list[ImportFix] = []
    if root_binding is None:
        spelling = f"{target_module}.{target_leaf}"
        fixes.append(ImportFix(binding, binding.name, "add_import", module=target_module))
    elif root_binding.kind == "import" and root_binding.module:
        module = root_binding.module
        if target_module == module:
            spelling = f"{root_binding.name}.{target_leaf}"
        elif target_module.startswith(module + "."):
            spelling = f"{root_binding.name}.{target_module[len(module) + 1 :]}.{target_leaf}"
        else:
            return None
    elif (
        root_binding.kind == "from-import"
        and root_binding.attr
        and (f"{ctx.resolver.absolute_module(root_binding)}.{root_binding.attr}" == target_module)
    ):
        spelling = f"{root_binding.name}.{target_leaf}"
    else:
        return None
    if all_covered:
        # The old from-import alias becomes unused once every usage is rewritten.
        fixes.append(ImportFix(binding, binding.name, "remove"))
    return SymbolPlan(spelling, tuple(fixes))


def symbol_edit(
    ctx: FileContext, node: ast.AST, *, old_path: str, spelling: str, label: str = ""
) -> Edit | None:
    """Replace the shortest ``Name``/``Attribute`` suffix chain of ``node`` that denotes ``old_path``."""
    chain: list[ast.AST] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        chain.append(cur)
        cur = cur.value
    chain.append(cur)
    best: ast.AST | None = None
    for candidate in chain:  # full chain first, root name last -> the last match is the shortest
        if ctx.resolves_to(candidate, old_path) is Tri.YES:
            best = candidate
    if best is None:
        return None
    span = ctx.span(best)
    return Edit(span.start.offset, span.end.offset, spelling, label)


def rewrite_symbol(
    ctx: FileContext,
    node: ast.AST,
    *,
    old_path: str,
    target: str,
    rewritten: Sequence[ast.AST] = (),
    message: str = "replace with the modernized form",
) -> Suggestion | None:
    """Convenience wrapper for single-site rewrites of a resolved ``Name`` / ``Attribute`` chain."""
    resolution = ctx.resolve(node)
    if resolution is None:
        return None
    plan = plan_symbol_rewrite(
        ctx, resolution.binding, target=target, rewritten=rewritten or (node,)
    )
    if plan is None:
        return None
    edit = symbol_edit(ctx, node, old_path=old_path, spelling=plan.spelling)
    if edit is None:
        return None
    return Suggestion(message, (edit,), "expr", (), plan.import_fixes)


# ----------------------------------------------------------------------------------------
# Deferred import maintenance (materialized by the engine after conflict resolution)
# ----------------------------------------------------------------------------------------


def materialize_import_fixes(
    ctx: FileContext, suggestions: Sequence[Suggestion]
) -> list[Suggestion]:
    """Turn deferred :class:`ImportFix` items into concrete edits once per file.

    ``remove``/``rename`` are applied only when every reference to the binding is covered by
    an edit in ``suggestions``; ``add_import`` is inserted once per module.  Returned
    suggestions are new objects; callers replace their findings' suggestions with them.
    """
    edits: list[Edit] = []
    for sug in suggestions:
        edits.extend(sug.edits)
    covered_ranges = [(e.start, e.end) for e in edits]

    def is_covered(span: Span) -> bool:
        return any(s <= span.start.offset and span.end.offset <= e for s, e in covered_ranges)

    added_modules: set[str] = set()
    out = list(suggestions)
    # Import statements whose aliases are *all* removed are deleted as a whole statement.
    removable: dict[int, tuple[ast.Import | ast.ImportFrom, set[str]]] = {}
    for sug in suggestions:
        for fix in sug.import_fixes:
            if fix.action == "remove" and isinstance(
                fix.binding.node, (ast.Import, ast.ImportFrom)
            ):
                entry = removable.setdefault(id(fix.binding.node), (fix.binding.node, set()))
                entry[1].add(fix.binding.name)
    whole_statement: set[int] = set()
    for key, (stmt, names) in removable.items():
        every = {
            a.asname or (a.name.split(".", 1)[0] if isinstance(stmt, ast.Import) else a.name)
            for a in stmt.names
        }
        if names >= every:
            whole_statement.add(key)
    seen_fixes: set[tuple] = set()
    seen_removals: set[tuple[int, int]] = (
        set()
    )  # identical deletions emitted through several findings
    for index, sug in enumerate(suggestions):
        if not sug.import_fixes:
            continue
        extra: list[Edit] = []
        for fix in sug.import_fixes:
            key = (fix.action, id(fix.binding), fix.new_attr, fix.module)
            if key in seen_fixes:
                continue  # the same import maintenance is attached to every finding that shares the binding
            seen_fixes.add(key)
            refs = ctx.references(fix.binding, fix.root_name)
            if fix.action in ("remove", "rename"):
                if not all(is_covered(ctx.span(r)) for r in refs):
                    continue
                stmt = fix.binding.node
                if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    continue
                if fix.action == "remove":
                    if id(stmt) in whole_statement and any(_is_edit(e, stmt, ctx) for e in edits):
                        continue
                    edit = _remove_alias_edit(
                        ctx, stmt, fix.binding, whole=id(stmt) in whole_statement
                    )
                else:
                    edit = _rename_alias_edit(ctx, stmt, fix.binding, fix.new_attr or "")
                if edit is not None and (edit.start, edit.end) in seen_removals:
                    continue
                if edit is not None and not _overlaps(edit, extra):
                    extra.append(edit)
                    if edit.content == "":
                        seen_removals.add((edit.start, edit.end))
            elif fix.action == "add_import" and fix.module and fix.module not in added_modules:
                root = fix.module.split(".", 1)[0]
                root_binding = ctx.resolver.lookup(ctx.tree.tree, root)
                if (
                    root_binding is not None
                    and root_binding.kind == "import"
                    and (
                        root_binding.module == fix.module
                        or fix.module.startswith((root_binding.module or "") + ".")
                    )
                ):
                    added_modules.add(
                        fix.module
                    )  # already imported (`import asyncio`): nothing to add
                    continue
                edit = _add_import_edit(ctx, fix.module)
                if edit is not None:
                    added_modules.add(fix.module)
                    extra.append(edit)
        if extra:
            out[index] = Suggestion(
                sug.message, (*sug.edits, *extra), sug.kind, sug.preserved_holes, ()
            )
    return out


def _overlaps(edit: Edit, edits: Iterable[Edit]) -> bool:
    return any(edit.start < e.end and e.start < edit.end for e in edits)


def _alias_refs(
    ctx: FileContext, stmt: ast.Import | ast.ImportFrom, binding: Binding
) -> list[ast.alias]:
    out: list[ast.alias] = []
    for alias in stmt.names:
        local = alias.asname or (
            alias.name.split(".", 1)[0] if isinstance(stmt, ast.Import) else alias.name
        )
        if local == binding.name:
            out.append(alias)
    return out


def _is_edit(edit: Edit, stmt: ast.stmt, ctx: FileContext) -> bool:
    span = ctx.span(stmt)
    return edit.start <= span.start.offset and span.end.offset <= edit.end


def _remove_alias_edit(
    ctx: FileContext, stmt: ast.Import | ast.ImportFrom, binding: Binding, *, whole: bool = False
) -> Edit | None:
    refs = _alias_refs(ctx, stmt, binding)
    if not refs:
        return None
    alias = refs[0]
    index = stmt.names.index(alias)
    if len(stmt.names) == 1 or whole:
        parent = ctx.tree.parent(stmt)
        body = getattr(parent, "body", None) if parent is not None else None
        if isinstance(body, list) and len(body) == 1 and not isinstance(parent, ast.Module):
            return None  # removing the only statement of a block would leave it empty
        line_start, _ = ctx.smap.line_span(stmt.lineno)  # type: ignore[attr-defined]
        _, line_end = ctx.smap.line_span(stmt.end_lineno)  # type: ignore[attr-defined]
        if line_end == line_start:  # last line without a trailing newline
            line_end = len(ctx.source)
        if ctx.comments_in(line_start, line_end):
            return None
        return Edit(line_start, line_end, "", "remove unused import")
    if ctx.comments_in(ctx.span(stmt).start.offset, ctx.span(stmt).end.offset):
        return None
    if index < len(stmt.names) - 1:
        start = ctx.span(alias).start.offset
        end = ctx.span(stmt.names[index + 1]).start.offset
    else:
        start = ctx.span(stmt.names[index - 1]).end.offset
        end = ctx.span(alias).end.offset
    return Edit(start, end, "", "remove unused import")


def _rename_alias_edit(
    ctx: FileContext, stmt: ast.Import | ast.ImportFrom, binding: Binding, new_attr: str
) -> Edit | None:
    refs = _alias_refs(ctx, stmt, binding)
    if not refs:
        return None
    alias = refs[0]
    span = ctx.span(alias)
    text = f"{new_attr} as {alias.asname}" if alias.asname else new_attr
    return Edit(span.start.offset, span.end.offset, text, f"import {new_attr}")


def _add_import_edit(ctx: FileContext, module: str) -> Edit | None:
    """Insert ``import <module>`` after the last top-level import (or after the docstring)."""
    body = ctx.tree.tree.body
    last_import: ast.stmt | None = None
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            last_import = stmt
    if last_import is not None:
        _, line_end = ctx.smap.line_span(last_import.end_lineno)  # type: ignore[attr-defined]
        if not ctx.source[:line_end].endswith("\n"):
            line_end = len(ctx.source)
            return Edit(line_end, line_end, f"\nimport {module}", f"add `import {module}`")
        return Edit(line_end, line_end, f"import {module}\n", f"add `import {module}`")
    anchor_line = 1
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        anchor_line = body[0].end_lineno or 1  # type: ignore[attr-defined]
        _, offset = ctx.smap.line_span(anchor_line)
        return Edit(offset, offset, f"\nimport {module}\n", f"add `import {module}`")
    if body:
        offset, _ = ctx.smap.line_span(body[0].lineno)  # type: ignore[attr-defined]
        return Edit(offset, offset, f"import {module}\n\n", f"add `import {module}`")
    return Edit(0, 0, f"import {module}\n", f"add `import {module}`")


def dotted(node: ast.AST) -> str | None:
    return dotted_name(node)
