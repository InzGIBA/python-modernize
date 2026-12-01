"""Shared helpers for rule detectors (the ``preds.rs`` of the Python family)."""

from __future__ import annotations

import ast
from collections.abc import Callable
from typing import TYPE_CHECKING

from python_modernize.engine import sugg
from python_modernize.engine.astutil import dotted_name, has_star_args, keyword_arg, positional_args
from python_modernize.engine.rule import Edit, Suggestion
from python_modernize.engine.scopes import Binding

if TYPE_CHECKING:
    from python_modernize.engine.context import FileContext
    from python_modernize.engine.version import Version


def callee_resolves(ctx: FileContext, call: ast.AST, *targets: str) -> bool:
    from python_modernize.engine.context import Tri

    return ctx.resolves_to(call.func, *targets) is Tri.YES  # type: ignore[attr-defined]


def method_name(call: ast.AST) -> str | None:
    """Leaf attribute name of a ``x.m(...)`` callee (``None`` unless an attribute call)."""
    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def simple_expr(node: ast.AST) -> bool:
    """Names, attributes, calls of those, literals: cheap and side-effect free to re-evaluate."""
    if isinstance(node, (ast.Name, ast.Attribute, ast.Constant)):
        return True
    if isinstance(node, ast.Call):
        return (
            isinstance(node.func, (ast.Name, ast.Attribute)) and not node.args and not node.keywords
        )
    return False


def atomic_expr(node: ast.AST) -> bool:
    return isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call, ast.Constant))


def needs_parens_for_union(node: ast.AST) -> bool:
    return not isinstance(
        node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call, ast.Constant, ast.BinOp)
    )


def replace_span(
    ctx: FileContext, node: ast.AST, text: str, message: str = "replace with the modernized form"
) -> Suggestion:
    span = ctx.span(node)
    return Suggestion(message, (Edit(span.start.offset, span.end.offset, text),))


def replace_node_with(ctx: FileContext, node: ast.AST, text: str) -> Edit:
    span = ctx.span(node)
    return Edit(span.start.offset, span.end.offset, text)


def rewrite_call(
    ctx: FileContext,
    call: ast.Call,
    *,
    old_path: str,
    target: str,
    args_text: str | None,
    rewritten: tuple[ast.AST, ...] = (),
    message: str = "replace with the modernized form",
    label: str = "",
) -> Suggestion | None:
    """Rewrite ``old_path(args)`` to ``target(args_text)`` honoring the file's import style."""
    resolution = ctx.resolve(call.func)
    if resolution is None:
        return None
    plan = sugg.plan_symbol_rewrite(
        ctx, resolution.binding, target=target, rewritten=rewritten or (call,)
    )
    if plan is None:
        return None
    spelling = plan.spelling
    text = spelling if args_text is None else f"{spelling}({args_text})"
    span = ctx.span(call)
    return Suggestion(
        message,
        (Edit(span.start.offset, span.end.offset, text, label),),
        import_fixes=plan.import_fixes,
    )


def rewrite_symbol_in_place(
    ctx: FileContext,
    node: ast.AST,
    *,
    old_path: str,
    target: str,
    rewritten: tuple[ast.AST, ...] = (),
    message: str = "replace with the modernized form",
) -> Suggestion | None:
    """Replace just the ``Name``/``Attribute`` chain ``node`` (e.g. the callee) with ``target``."""
    return sugg.rewrite_symbol(
        ctx, node, old_path=old_path, target=target, rewritten=rewritten or (node,), message=message
    )


def arg_text(ctx: FileContext, node: ast.AST) -> str:
    return ctx.segment(node)


def kwarg_text(ctx: FileContext, kw: ast.keyword) -> str:
    value = ctx.segment(kw.value)
    return f"{kw.arg}={value}" if kw.arg else f"**{value}"


def call_args_text(
    ctx: FileContext,
    call: ast.Call,
    *,
    drop: set[str] | None = None,
    keep_positions: int | None = None,
) -> str:
    parts: list[str] = []
    for index, arg in enumerate(call.args):
        if keep_positions is not None and index >= keep_positions:
            break
        parts.append(
            f"*{ctx.segment(arg.value)}" if isinstance(arg, ast.Starred) else ctx.segment(arg)
        )
    for kw in call.keywords:
        if drop and kw.arg in drop:
            continue
        parts.append(kwarg_text(ctx, kw))
    return ", ".join(parts)


def all_args(ctx: FileContext, call: ast.Call) -> list[str]:
    out = [ctx.segment(a) for a in call.args]
    out.extend(kwarg_text(ctx, kw) for kw in call.keywords)
    return out


def name_node(node: ast.AST) -> str | None:
    return dotted_name(node)


def single_positional(call: ast.Call) -> ast.AST | None:
    args = positional_args(call)
    if len(args) != 1 or has_star_args(call) or call.keywords:
        return None
    return args[0]


def subscript_value(node: ast.AST) -> ast.AST | None:
    if isinstance(node, ast.Subscript):
        return node.value
    return None


def slice_items(node: ast.AST) -> list[ast.AST] | None:
    """``X[a, b]`` -> ``[a, b]``; ``X[a]`` -> ``[a]``; ``X[*ts]`` -> ``None`` (star unpacking)."""
    sl = node.slice  # type: ignore[attr-defined]
    if isinstance(sl, ast.Tuple):
        if any(isinstance(e, ast.Starred) for e in sl.elts):
            return None
        return list(sl.elts)
    if isinstance(sl, ast.Starred):
        return None
    return [sl]


def subscript_text(ctx: FileContext, items: list[ast.AST]) -> str:
    return ", ".join(ctx.segment(i) for i in items)


def keyword_names(call: ast.Call) -> set[str]:
    return {kw.arg for kw in call.keywords if kw.arg}


def grouped_plans(
    ctx: FileContext,
    finding_nodes: list[ast.AST],
    *,
    symbol_of: Callable[[ast.AST], ast.AST | None],
    target_of: Callable[[Binding, str], str | None],
) -> list[tuple[ast.AST, ast.AST, sugg.SymbolPlan]]:
    """Plan symbol rewrites once per *binding* so import maintenance sees every rewritten reference.

    ``symbol_of(finding_node)`` returns the ``Name``/``Attribute`` chain the finding rewrites
    (or ``None``); ``target_of(binding, resolved_path)`` returns the new dotted path (or
    ``None``).  Returns ``(finding_node, symbol_node, plan)`` triples; nodes whose plan fails
    are reported through ``ctx.reject`` so ``why`` can explain them.
    """
    groups: dict[int, tuple[Binding, list[tuple[ast.AST, ast.AST]]]] = {}
    for finding in finding_nodes:
        symbol = symbol_of(finding)
        if symbol is None:
            continue
        resolution = ctx.resolve(symbol)
        if resolution is None:
            ctx.reject(finding, "the symbol does not resolve to an import (shadowed or local)")
            continue
        target = target_of(resolution.binding, resolution.path)
        if target is None:
            continue
        # One plan per (binding, target): a module binding such as ``heapq`` serves several names.
        groups.setdefault((id(resolution.binding), target), (resolution.binding, target, []))[
            2
        ].append((finding, symbol))
    out: list[tuple[ast.AST, ast.AST, sugg.SymbolPlan]] = []
    for binding, target, members in groups.values():
        plan = sugg.plan_symbol_rewrite(
            ctx, binding, target=target, rewritten=tuple(f for f, _s in members)
        )
        if plan is None:
            for finding, _s in members:
                ctx.reject(
                    finding, f"cannot spell `{target}` in this scope without conflicting bindings"
                )
            continue
        for finding, symbol in members:
            out.append((finding, symbol, plan))
    return out


def since_ok(ctx: FileContext, version: Version) -> bool:
    return ctx.py_min >= version


def find_keyword(call: ast.Call, name: str) -> ast.keyword | None:
    return keyword_arg(call, name)


def attr_chain(node: ast.AST, *names: str) -> bool:
    """True when ``node`` is a dotted chain ending in ``names`` (e.g. ``attr_chain(x, "os", "path")``)."""
    dotted = dotted_name(node)
    return (
        dotted is not None and dotted.split(".")[-len(names) :] == list(names) if names else False
    )
