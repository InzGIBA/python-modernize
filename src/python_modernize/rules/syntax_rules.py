"""Syntax-level opt-in rules (new syntax that replaces older spellings)."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from python_modernize.engine.rule import Edit, Rule, Suggestion, rule

if TYPE_CHECKING:
    from python_modernize.engine.context import FileContext


@rule
class Pep758ExceptWithoutParens(Rule):
    """``except (ValueError, TypeError):`` -> ``except ValueError, TypeError:`` (PEP 758, 3.14; opt-in style)."""

    id = "pep758-except-without-parens"
    roots = (ast.ExceptHandler,)
    needles = ("except",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.ExceptHandler)
            or node.name is not None
            or not isinstance(node.type, ast.Tuple)
        ):
            return
        if not node.type.elts:
            return
        span = ctx.span(node.type)
        # Python 3.14+ parses the unparenthesized form as a Tuple too: only rewrite when the
        # parentheses are literally present in the source.
        if (
            ctx.source[span.start.offset : span.start.offset + 1] != "("
            or ctx.source[span.end.offset - 1 : span.end.offset] != ")"
        ):
            ctx.reject(node, "the exception tuple is not parenthesized (already PEP 758 form)")
            return
        parts = [ctx.segment(e) for e in node.type.elts]
        ctx.emit(
            self,
            node,
            suggestion=Suggestion(
                "replace with the modernized form",
                (Edit(span.start.offset, span.end.offset, ", ".join(parts)),),
            ),
        )


@rule
class FStringSelfDocumenting(Rule):
    """``f"x={x!r}"`` -> ``f"{x=}"`` (PEP 498 `=` specifier, 3.8; opt-in style)."""

    id = "f-string-self-documenting"
    roots = (ast.JoinedStr,)
    needles = "{"

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.JoinedStr):
            return
        if len(node.values) != 2:
            return
        prefix, expr = node.values
        if not (
            isinstance(prefix, ast.Constant)
            and isinstance(prefix.value, str)
            and isinstance(expr, ast.FormattedValue)
        ):
            return
        if expr.conversion not in (114, 115) or expr.format_spec is not None:
            return
        if not isinstance(expr.value, ast.Name):
            return
        name = expr.value.id
        if prefix.value != f"{name}=":
            return
        source = ctx.segment(node)
        if f"{{{name}=" in source:
            ctx.reject(node, "already uses the `=` specifier")
            return
        span = ctx.span(node)
        quote = source[1] if len(source) > 1 else None
        if quote is None or quote not in "\"'":
            return
        conv = "r" if expr.conversion == 114 else "s"
        ctx.emit(
            self,
            node,
            suggestion=Suggestion(
                "replace with the modernized form",
                (Edit(span.start.offset, span.end.offset, f"f{quote}{{{name}=!{conv}}}{quote}"),),
            ),
        )
