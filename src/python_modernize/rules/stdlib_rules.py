"""Standard-library modernization rules (``C1`` exact and ``C3`` check detectors)."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING, ClassVar

from python_modernize.engine import sugg
from python_modernize.engine.astutil import dotted_name, keyword_arg, positional_args
from python_modernize.engine.context import Tri
from python_modernize.engine.rule import Edit, Rule, Suggestion, rule
from python_modernize.rules._util import simple_expr

if TYPE_CHECKING:
    from python_modernize.engine.context import FileContext


def _sub(
    ctx: FileContext,
    node: ast.AST,
    edits: tuple[Edit, ...],
    message: str = "replace with the modernized form",
    import_fixes: tuple = (),
    kind: str = "expr",
) -> Suggestion:
    return Suggestion(message, edits, kind, (), import_fixes)  # type: ignore[arg-type]


# ----------------------------------------------------------------------------------------
# functools / datetime / logging — exact renames
# ----------------------------------------------------------------------------------------


@rule
class FunctoolsCache(Rule):
    """``@functools.lru_cache(maxsize=None)`` -> ``@functools.cache`` (3.9)."""

    id = "functools-cache"
    roots = (ast.Call,)
    needles = ("lru_cache",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Call):
            return
        callee = node.func
        name = dotted_name(callee)
        if name is None or not name.endswith("lru_cache"):
            return
        if ctx.resolves_to(callee, "functools.lru_cache") is not Tri.YES:
            ctx.reject(node, "callee does not resolve to `functools.lru_cache`")
            return
        if any(a is None for a in node.args) or any(kw.arg is None for kw in node.keywords):
            ctx.reject(node, "call uses `*args`/`**kwargs`, so the `maxsize` cannot be proven")
            return
        maxsize = keyword_arg(node, "maxsize")
        if maxsize is None:
            if len(node.args) == 1:
                maxsize_val = node.args[0]
            else:
                ctx.reject(node, "call passes no `maxsize`")
                return
        else:
            maxsize_val = maxsize.value
        if not (
            isinstance(maxsize_val, ast.Constant)
            and maxsize_val.value is None
            and type(maxsize_val.value) is type(None)
        ):
            ctx.reject(node, "`maxsize` is not the literal `None`")
            return
        typed = keyword_arg(node, "typed")
        if typed is not None and not (
            isinstance(typed.value, ast.Constant) and typed.value.value is False
        ):
            ctx.reject(node, "`typed=True` has no `functools.cache` equivalent")
            return
        if any(kw.arg not in ("maxsize", "typed") for kw in node.keywords) or len(node.args) > 1:
            ctx.reject(node, "unexpected extra arguments to `lru_cache`")
            return
        plan = _plan(ctx, callee, "functools.cache")
        if plan is None:
            ctx.reject(node, "cannot spell `functools.cache` in this scope")
            return
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, plan.spelling),),
                import_fixes=plan.import_fixes,
            ),
        )


def _plan(ctx: FileContext, symbol: ast.AST, target: str, rewritten: tuple[ast.AST, ...] = ()):
    """Plan a symbol rewrite; a symbol that is not imported at all (builtin callee, local receiver)
    gets the fully qualified spelling plus the needed ``import``."""
    resolution = ctx.resolve(symbol)
    if resolution is None:
        return sugg.plan_new_symbol(ctx, target, at=symbol)
    return sugg.plan_symbol_rewrite(
        ctx, resolution.binding, target=target, rewritten=rewritten or (symbol,)
    )


@rule
class DatetimeUtc(Rule):
    """``datetime.timezone.utc`` -> ``datetime.UTC`` (3.11)."""

    id = "datetime-utc"
    roots = (ast.Attribute,)
    needles = ("utc",)

    def check(self, ctx: FileContext) -> None:
        from python_modernize.rules._util import grouped_plans

        findings = []
        for node in ast.walk(ctx.tree.tree):
            if not isinstance(node, ast.Attribute) or node.attr != "utc":
                continue
            if ctx.resolves_to(node, "datetime.timezone.utc") is not Tri.YES:
                if (
                    isinstance(node.value, (ast.Name, ast.Attribute))
                    and isinstance(node.value, (ast.Name,))
                    and node.value.id in ("timezone", "tz")
                ):
                    ctx.reject(node, "does not resolve to `datetime.timezone.utc`")
                continue
            parent = ctx.tree.parent(node)
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue  # ``timezone.utc.something``: not the constant itself
            findings.append(node)
        for finding, symbol, plan in grouped_plans(
            ctx,
            findings,
            symbol_of=lambda f: f,
            target_of=lambda binding, path: (
                "datetime.UTC" if path == "datetime.timezone.utc" else None
            ),
        ):
            span = ctx.span(symbol)
            ctx.emit(
                self,
                finding,
                suggestion=_sub(
                    ctx,
                    finding,
                    (Edit(span.start.offset, span.end.offset, plan.spelling),),
                    import_fixes=plan.import_fixes,
                ),
            )


@rule
class LoggingWarn(Rule):
    """``logging.warn(...)`` -> ``logging.warning(...)``; ``logging.WARN`` -> ``logging.WARNING`` (legacy aliases)."""

    id = "logging-warn"
    roots = (ast.Attribute,)
    needles = ("warn",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Attribute) or node.attr not in ("warn", "WARN"):
            return
        parent = ctx.tree.parent(node)
        if node.attr == "WARN" and isinstance(parent, ast.Attribute) and parent.value is node:
            return
        if ctx.resolves_to(node, "logging.warn", "logging.WARN") is Tri.YES:
            resolution = ctx.resolve(node)
            if resolution is None:
                return
            new_path = "logging.warning" if node.attr == "warn" else "logging.WARNING"
            plan = sugg.plan_symbol_rewrite(
                ctx, resolution.binding, target=new_path, rewritten=(node,)
            )
            if plan is None:
                ctx.reject(node, f"cannot spell `{new_path}` in this scope")
                return
            span = ctx.span(node)
            ctx.emit(
                self,
                node,
                suggestion=_sub(
                    ctx,
                    node,
                    (Edit(span.start.offset, span.end.offset, plan.spelling),),
                    import_fixes=plan.import_fixes,
                ),
            )
            return
        if ctx.resolves_to(node, "logging.Logger.warn", "logging.Logger.WARN") is Tri.YES:
            span = ctx.span(node)
            new = "warning" if node.attr == "warn" else "WARNING"
            ctx.emit(
                self,
                node,
                suggestion=_sub(
                    ctx, node, (Edit(span.end.offset - len(node.attr), span.end.offset, new),)
                ),
            )
            return
        if (
            node.attr == "warn"
            and isinstance(parent, ast.Call)
            and parent.func is node
            and "import logging" in ctx.source
        ):
            # ``logger.warn(...)``: the receiver type cannot be proven, so keep the rename but flag it.
            span = ctx.span(node)
            ctx.emit(
                self,
                node,
                suggestion=_sub(
                    ctx, node, (Edit(span.end.offset - len(node.attr), span.end.offset, "warning"),)
                ),
            ).check(
                "verify the receiver is a `logging.Logger` (`warn` is a legacy alias of `warning`)",
                verified_by="build",
            )


@rule
class SysExcInfo(Rule):
    """``sys.exc_info()[1]`` -> ``sys.exception()`` (3.11)."""

    id = "sys-exc-info"
    roots = (ast.Subscript,)
    needles = ("exc_info",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Subscript) or not isinstance(node.value, ast.Call):
            return
        call = node.value
        sl = node.slice
        if not (isinstance(sl, ast.Constant) and type(sl.value) is int and sl.value == 1):
            return
        if ctx.resolves_to(call.func, "sys.exc_info") is not Tri.YES:
            return
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx, node, (Edit(span.start.offset, span.end.offset, "sys.exception()"),)
            ),
        )


# ----------------------------------------------------------------------------------------
# toml / pytz / dateutil — dependency replacements
# ----------------------------------------------------------------------------------------


@rule
class TomliToTomllib(Rule):
    """``import tomli`` -> ``import tomllib`` (PEP 680, 3.11)."""

    id = "tomli-to-tomllib"
    roots = (ast.Import, ast.ImportFrom)
    needles = ("tomli",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "tomli" and alias.asname is not None:
                    ctx.reject(
                        node,
                        "aliased `import tomli as x` is rewritten through its usages; rename to `tomllib` by hand",
                    )
                    return
            if not any(alias.name == "tomli" for alias in node.names):
                return
            binding = ctx.resolver.lookup(node, "tomli")
            if binding is None or binding.kind != "import":
                return
            refs = ctx.references(binding, "tomli")
            plan = sugg.plan_symbol_rewrite(ctx, binding, target="tomllib", rewritten=(node, *refs))
            if plan is None:
                ctx.reject(node, "cannot spell `tomllib` in this scope")
                return
            edits: list[Edit] = []
            for alias in node.names:
                if alias.name == "tomli":
                    span = ctx.span(alias)
                    edits.append(
                        Edit(span.start.offset, span.start.offset + len("tomli"), plan.spelling)
                    )
            for ref in refs:
                rspan = ctx.span(ref)
                edits.append(Edit(rspan.start.offset, rspan.end.offset, plan.spelling))
            uses_load = any(
                isinstance(n, ast.Attribute)
                and n.attr == "load"
                and ctx.resolves_to(n, "tomli.load") is Tri.YES
                for n in ast.walk(ctx.tree.tree)
            )
            builder = ctx.emit(
                self,
                node,
                suggestion=Suggestion(
                    "import tomllib and use it at every reference",
                    tuple(edits),
                    "module",
                    (),
                    plan.import_fixes,
                    display=f"import {plan.spelling}",
                ),
            )
            if uses_load:
                builder.check(
                    'verify `tomllib.load()` receives a binary-mode file object (`open(path, "rb")`); `tomli.load()` accepted text mode',
                    verified_by="build",
                )
            return
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "tomli":
            if any(alias.name not in ("load", "loads", "TOMLDecodeError") for alias in node.names):
                ctx.reject(node, "`tomli` exposes names that `tomllib` does not")
                return
            stmt_span = ctx.span(node)
            line_end = ctx.source.find("\n", stmt_span.start.offset)
            line = ctx.source[
                stmt_span.start.offset : line_end if line_end != -1 else len(ctx.source)
            ]
            idx = line.find("tomli")
            if idx == -1:
                return
            edit = Edit(
                stmt_span.start.offset + idx, stmt_span.start.offset + idx + len("tomli"), "tomllib"
            )
            builder = ctx.emit(
                self,
                node,
                suggestion=Suggestion(
                    "import tomllib",
                    (edit,),
                    "module",
                    display=(line[:idx] + "tomllib" + line[idx + len("tomli") :]).strip(),
                ),
            )
            if any(alias.name == "load" for alias in node.names):
                builder.check(
                    "verify `tomllib.load()` receives a binary-mode file object; `tomli.load()` accepted text mode",
                    verified_by="build",
                )


@rule
class TomlToTomllib(Rule):
    """``toml.loads(s)`` -> ``tomllib.loads(s)`` (PEP 680, 3.11); ``toml.load`` needs a binary file object."""

    id = "toml-to-tomllib"
    roots = (ast.Call,)
    needles = ("toml",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Call):
            return
        name = dotted_name(node.func)
        if name not in ("toml.loads", "toml.load"):
            return
        if ctx.resolves_to(node.func, "toml.loads", "toml.load") is not Tri.YES:
            return
        resolution = ctx.resolve(node.func)
        if resolution is None:
            return
        if name.endswith(".load"):
            ctx.emit(self, node).check(
                '`tomllib.load()` requires a binary-mode file object and does not accept path strings; open with `"rb"`',
                verified_by="build",
            )
            return
        plan = sugg.plan_symbol_rewrite(
            ctx, resolution.binding, target="tomllib.loads", rewritten=(node,)
        )
        if plan is None:
            ctx.reject(node, "cannot spell `tomllib.loads` in this scope")
            return
        args = ", ".join(
            [
                *(ctx.segment(a) for a in node.args),
                *(
                    f"{kw.arg}={ctx.segment(kw.value)}" if kw.arg else f"**{ctx.segment(kw.value)}"
                    for kw in node.keywords
                ),
            ]
        )
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, f"{plan.spelling}({args})"),),
                import_fixes=plan.import_fixes,
            ),
        )


@rule
class PytzUtc(Rule):
    """``pytz.utc`` -> ``datetime.UTC`` (3.11) when used as a ``tzinfo``."""

    id = "pytz-utc"
    roots = (ast.Attribute,)
    needles = ("pytz",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Attribute) or node.attr != "utc":
            return
        if ctx.resolves_to(node, "pytz.utc") is not Tri.YES:
            return
        parent = ctx.tree.parent(node)
        if isinstance(parent, ast.Attribute):
            return  # ``pytz.utc.localize(...)`` is a pytz-specific API; no drop-in replacement
        span = ctx.span(node)
        root_binding = ctx.resolver.lookup(node, "datetime")
        spelling = (
            "datetime.UTC"
            if root_binding is None or root_binding.kind != "import"
            else f"{root_binding.name}.UTC"
        )
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(ctx, node, (Edit(span.start.offset, span.end.offset, spelling),)),
        )
        builder.check(
            "`pytz.utc` is a pytz tzinfo; `datetime.UTC` is a fixed-offset zone — use `dt.replace(tzinfo=datetime.UTC)` instead of `localize()`",
            verified_by="reading",
        )


@rule
class DateutilIsoparse(Rule):
    """``dateutil.parser.isoparse(s)`` -> ``datetime.fromisoformat(s)`` (3.11 parses full ISO 8601)."""

    id = "dateutil-isoparse"
    roots = (ast.Call,)
    needles = ("isoparse",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or ctx.resolves_to(node.func, "dateutil.parser.isoparse") is not Tri.YES
        ):
            return
        args = positional_args(node)
        if len(args) != 1 or node.keywords:
            ctx.reject(node, "`isoparse` is called with more than one argument")
            return
        builder = ctx.emit(self, node)
        builder.check(
            "`datetime.fromisoformat` returns naive datetimes for naive input and aware ones for offset input, like `isoparse`; verify `date` vs `datetime` expectations",
            verified_by="reading",
        )


# ----------------------------------------------------------------------------------------
# numeric / iteration idioms
# ----------------------------------------------------------------------------------------


@rule
class IntBitCount(Rule):
    """``bin(x).count("1")`` -> ``x.bit_count()`` (3.10)."""

    id = "int-bit-count"
    roots = (ast.Call,)
    needles = ("bin",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr != "count"
        ):
            return
        recv = node.func.value
        if (
            not isinstance(recv, ast.Call)
            or ctx.resolves_to(recv.func, "builtins.bin") is not Tri.YES
        ):
            return
        if (
            len(node.args) != 1
            or node.keywords
            or not (isinstance(node.args[0], ast.Constant) and node.args[0].value == "1")
        ):
            ctx.reject(node, '`.count()` is not called with the literal `"1"`')
            return
        inner = recv.args
        if len(inner) != 1 or isinstance(inner[0], ast.Starred):
            ctx.reject(node, "`bin()` is not called with exactly one argument")
            return
        receiver = ctx.segment(inner[0])
        if not isinstance(
            inner[0], (ast.Name, ast.Attribute, ast.Call, ast.Constant, ast.Subscript)
        ):
            receiver = f"({receiver})"
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx, node, (Edit(span.start.offset, span.end.offset, f"{receiver}.bit_count()"),)
            ),
        )


@rule
class ItertoolsPairwise(Rule):
    """``zip(xs, xs[1:])`` -> ``itertools.pairwise(xs)`` (3.10)."""

    id = "itertools-pairwise"
    roots = (ast.Call,)
    needles = ("zip",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or ctx.resolves_to(node.func, "builtins.zip") is not Tri.YES
        ):
            return
        if len(node.args) != 2 or node.keywords:
            return
        first, second = node.args
        if not (
            isinstance(second, ast.Subscript)
            and isinstance(second.value, (ast.Name, ast.Attribute))
        ):
            return
        sl = second.slice
        if not (
            isinstance(sl, ast.Slice)
            and isinstance(sl.lower, ast.Constant)
            and sl.lower.value == 1
            and sl.upper is None
            and sl.step is None
        ):
            ctx.reject(node, "the second argument is not `xs[1:]`")
            return
        if ctx.segment(first) != ctx.segment(second.value):
            return
        if not simple_expr(first):
            ctx.reject(
                node,
                "the iterable is not a simple expression; it would be evaluated once instead of twice",
            )
            return
        plan = _plan(ctx, node.func, "itertools.pairwise", rewritten=(node,))
        if plan is None:
            return
        span = ctx.span(node)
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (
                    Edit(
                        span.start.offset, span.end.offset, f"{plan.spelling}({ctx.segment(first)})"
                    ),
                ),
                import_fixes=plan.import_fixes,
            ),
        )
        builder.with_specificity(30)


@rule
class MathProd(Rule):
    """``functools.reduce(operator.mul, xs, 1)`` -> ``math.prod(xs)`` (3.8)."""

    id = "math-prod"
    roots = (ast.Call,)
    needles = ("reduce",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or ctx.resolves_to(node.func, "functools.reduce") is not Tri.YES
        ):
            return
        if len(node.args) == 2:
            func, seq = node.args
        elif len(node.args) == 3:
            func, seq, start = node.args
            if not (
                isinstance(start, ast.Constant) and type(start.value) is int and start.value == 1
            ):
                ctx.reject(node, "`reduce` start value is not the integer `1`")
                return
        else:
            return
        if node.keywords:
            return
        if ctx.resolves_to(func, "operator.mul") is not Tri.YES:
            if (
                isinstance(func, ast.Lambda)
                and len(func.args.args) == 2
                and isinstance(func.body, ast.BinOp)
                and isinstance(func.body.op, ast.Mult)
            ):
                params = [a.arg for a in func.args.args]
                if (
                    isinstance(func.body.left, ast.Name)
                    and isinstance(func.body.right, ast.Name)
                    and {func.body.left.id, func.body.right.id} == set(params)
                ):
                    pass
                else:
                    ctx.reject(node, "the lambda is not ``lambda a, b: a * b``")
                    return
            else:
                ctx.reject(
                    node, "the reduced function is not `operator.mul` / ``lambda a, b: a * b``"
                )
                return
        plan = _plan(ctx, node.func, "math.prod", rewritten=(node,))
        if plan is None:
            return
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, f"{plan.spelling}({ctx.segment(seq)})"),),
                import_fixes=plan.import_fixes,
            ),
        )


@rule
class MathGcdLcmVariadic(Rule):
    """``math.gcd(math.gcd(a, b), c)`` -> ``math.gcd(a, b, c)`` (3.9)."""

    id = "math-gcd-lcm-variadic"
    roots = (ast.Call,)
    needles = ()
    any_needles = ("gcd", "lcm")

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        for fn in ("gcd", "lcm"):
            if ctx.resolves_to(node.func, f"math.{fn}") is Tri.YES:  # type: ignore[attr-defined]
                break
        else:
            return
        if not isinstance(node, ast.Call) or len(node.args) < 2 or node.keywords:
            return
        if not any(
            isinstance(a, ast.Call) and ctx.resolves_to(a.func, f"math.{fn}") is Tri.YES
            for a in node.args
        ):
            return
        flattened: list[str] = []
        for arg in node.args:
            if (
                isinstance(arg, ast.Call)
                and ctx.resolves_to(arg.func, f"math.{fn}") is Tri.YES
                and not arg.keywords
            ):
                inner = arg.args
                if any(isinstance(a, ast.Starred) for a in inner):
                    ctx.reject(node, "nested call uses `*args`")
                    return
                flattened.extend(ctx.segment(a) for a in inner)
            else:
                flattened.append(ctx.segment(arg))
        span = ctx.span(node)
        callee = ctx.segment(node.func)
        prefix = callee[: -len(fn)] if callee.endswith(fn) else f"{callee}."
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (
                    Edit(
                        span.start.offset, span.end.offset, f"{prefix}{fn}({', '.join(flattened)})"
                    ),
                ),
            ),
        )


@rule
class MathSumprod(Rule):
    """``sum(x * y for x, y in zip(a, b))`` -> ``math.sumprod(a, b)`` (3.12; more accurate for floats)."""

    id = "math-sumprod"
    roots = (ast.Call,)
    needles = ("sum",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or ctx.resolves_to(node.func, "builtins.sum") is not Tri.YES
        ):
            return
        if len(node.args) != 1 or node.keywords:
            return
        gen = node.args[0]
        if (
            not isinstance(gen, ast.GeneratorExp)
            or len(gen.generators) != 1
            or gen.generators[0].ifs
        ):
            return
        comp = gen.generators[0]
        if (
            not isinstance(comp.iter, ast.Call)
            or ctx.resolves_to(comp.iter.func, "builtins.zip") is not Tri.YES
        ):
            return
        if len(comp.iter.args) != 2 or comp.iter.keywords:
            ctx.reject(node, "`zip` is not called with exactly two iterables (or uses `strict=`)")
            return
        body = gen.elt
        if not (
            isinstance(body, ast.BinOp)
            and isinstance(body.op, ast.Mult)
            and isinstance(body.left, ast.Name)
            and isinstance(body.right, ast.Name)
        ):
            return
        targets = (
            [t.id for t in comp.target.elts]
            if isinstance(comp.target, ast.Tuple)
            and all(isinstance(t, ast.Name) for t in comp.target.elts)
            else []
        )
        if len(targets) != 2 or {body.left.id, body.right.id} != set(targets):
            return
        left_name, right_name = targets
        a, b = comp.iter.args
        order_ok = (body.left.id == left_name and body.right.id == right_name) or (
            body.left.id == right_name and body.right.id == left_name
        )
        if not order_ok:
            return
        plan = _plan(ctx, node.func, "math.sumprod", rewritten=(node,))
        if plan is None:
            return
        span = ctx.span(node)
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (
                    Edit(
                        span.start.offset,
                        span.end.offset,
                        f"{plan.spelling}({ctx.segment(a)}, {ctx.segment(b)})",
                    ),
                ),
                import_fixes=plan.import_fixes,
            ),
        )
        builder.check(
            "`math.sumprod` uses extended precision for floats, so results can differ in the last ulp from `sum(x * y)`",
            verified_by="reading",
        )


@rule
class DictMerge(Rule):
    """``{**a, **b}`` -> ``a | b`` (PEP 584, 3.9)."""

    id = "dict-merge"
    roots = (ast.Dict,)
    needles = ("**",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Dict) or len(node.keys) < 2:
            return
        if not all(k is None for k in node.keys):
            return  # mixed literal keys: ``{**a, "k": v}`` is clearer as-is
        if any(isinstance(v, ast.Dict) and None in v.keys for v in node.values):
            return  # nested merges are handled by the inner finding first
        all_literal = all(
            isinstance(v, ast.Dict)
            or (
                isinstance(v, ast.Call)
                and dotted_name(v.func)
                in ("dict", "collections.OrderedDict", "collections.defaultdict")
            )
            for v in node.values
        )
        parts = [ctx.segment(v) for v in node.values]
        for i, v in enumerate(node.values):
            if not isinstance(v, (ast.Name, ast.Attribute, ast.Call, ast.Dict, ast.Subscript)):
                parts[i] = f"({parts[i]})"
        span = ctx.span(node)
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx, node, (Edit(span.start.offset, span.end.offset, " | ".join(parts)),)
            ),
        )
        if not all_literal:
            builder.check(
                "verify every operand is a `dict` (`|` is not defined for arbitrary `Mapping`s) and that non-str keys are intended (`{**a, **b}` accepts any hashable key)",
                verified_by="build",
            )


@rule
class StrRemoveprefix(Rule):
    """``s[len(p):] if s.startswith(p) else s`` -> ``s.removeprefix(p)`` (PEP 616, 3.9)."""

    id = "str-removeprefix"
    roots = (ast.IfExp,)
    needles = ()
    any_needles = ("startswith", "endswith")

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.IfExp):
            return
        test = node.test
        if not (
            isinstance(test, ast.Call)
            and isinstance(test.func, ast.Attribute)
            and test.func.attr in ("startswith", "endswith")
            and len(test.args) == 1
            and not test.keywords
        ):
            ctx.reject(
                node,
                "the condition is not a single-argument ``s.startswith(p)`` / ``s.endswith(p)`` call",
            )
            return
        recv, prefix = test.func.value, test.args[0]
        if not isinstance(recv, (ast.Name, ast.Attribute)):
            ctx.reject(node, "the receiver is not a simple name/attribute")
            return
        recv_text = ctx.segment(recv)
        prefix_text = ctx.segment(prefix)
        body = node.body
        if not (
            isinstance(body, ast.Subscript)
            and ctx.segment(body.value) == recv_text
            and isinstance(node.orelse, (ast.Name, ast.Attribute))
            and ctx.segment(node.orelse) == recv_text
        ):
            ctx.reject(node, "branches are not ``s[...]`` / ``s`` for the same receiver")
            return
        sl = body.slice
        if not isinstance(sl, ast.Slice):
            return
        is_len = lambda e, arg: (  # noqa: E731
            isinstance(e, ast.Call)
            and ctx.resolves_to(e.func, "builtins.len") is Tri.YES
            and len(e.args) == 1
            and ctx.segment(e.args[0]) == arg
        )
        method = None
        if (
            test.func.attr == "startswith"
            and is_len(sl.lower, prefix_text)
            and sl.upper is None
            and sl.step is None
        ):
            method = "removeprefix"
        elif test.func.attr == "endswith" and sl.lower is None and sl.step is None:
            upper = sl.upper
            neg_len = (
                isinstance(upper, ast.UnaryOp)
                and isinstance(upper.op, ast.USub)
                and is_len(upper.operand, prefix_text)
            )
            diff = (
                isinstance(upper, ast.BinOp)
                and isinstance(upper.op, ast.Sub)
                and is_len(upper.left, recv_text)
                and is_len(upper.right, prefix_text)
            )
            if neg_len or diff:
                method = "removesuffix"
        if method is None:
            ctx.reject(node, "the slice does not strip exactly the tested prefix/suffix")
            return
        if not isinstance(recv, (ast.Name, ast.Attribute)):
            recv_text = f"({recv_text})"
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, f"{recv_text}.{method}({prefix_text})"),),
            ),
        )


# ----------------------------------------------------------------------------------------
# asyncio
# ----------------------------------------------------------------------------------------


@rule
class AsyncioToThread(Rule):
    """``await loop.run_in_executor(None, f, *args)`` -> ``await asyncio.to_thread(f, *args)`` (3.9)."""

    id = "asyncio-to-thread"
    roots = (ast.Call,)
    needles = ("run_in_executor",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr != "run_in_executor"
        ):
            return
        if len(node.args) < 2 or node.keywords:
            ctx.reject(
                node, "`run_in_executor` needs a positional executor and at least one more argument"
            )
            return
        if not (isinstance(node.args[0], ast.Constant) and node.args[0].value is None):
            ctx.reject(
                node,
                "a custom executor is passed; `asyncio.to_thread` always uses the default executor",
            )
            return
        parent = ctx.tree.parent(node)
        if not (isinstance(parent, ast.Await) and parent.value is node):
            ctx.reject(node, "the call is not awaited")
            return
        if not ctx.in_async_function(node):
            ctx.reject(node, "not inside an `async def`")
            return
        plan = _plan(ctx, node.func, "asyncio.to_thread", rewritten=(node,))
        if plan is None:
            ctx.reject(node, "cannot spell `asyncio.to_thread` in this scope")
            return
        rest = ", ".join([ctx.segment(a) for a in node.args[1:]])
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, f"{plan.spelling}({rest})"),),
                import_fixes=plan.import_fixes,
            ),
        )


@rule
class AsyncioRun(Rule):
    """``loop = asyncio.new_event_loop()`` + ``loop.run_until_complete(...)`` -> ``asyncio.run(...)`` (3.7)."""

    id = "asyncio-run"
    roots = (ast.Call,)
    needles = ("run_until_complete",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr != "run_until_complete"
        ):
            return
        recv = node.func.value
        if not isinstance(recv, ast.Name):
            ctx.reject(node, "the loop is not a local variable; rewrite manually")
            return
        binding = ctx.resolver.lookup(recv, recv.id)
        if binding is None or binding.kind != "local":
            ctx.reject(node, f"`{recv.id}` is not a local loop variable")
            return
        created = False
        for stmt in ast.walk(ctx.tree.tree):
            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id == recv.id
                and isinstance(stmt.value, ast.Call)
            ):
                name = dotted_name(stmt.value.func)
                if name in (
                    "asyncio.new_event_loop",
                    "asyncio.get_event_loop",
                    "asyncio.get_event_loop_policy",
                ) or (name is not None and name.endswith(".new_event_loop")):
                    created = True
        if not created:
            ctx.reject(
                node,
                "no `asyncio.new_event_loop()` / `get_event_loop()` assignment found for this loop variable",
            )
            return
        other_uses = [
            n
            for n in ast.walk(ctx.tree.tree)
            if isinstance(n, ast.Name)
            and n.id == recv.id
            and isinstance(n.ctx, ast.Load)
            and not (
                isinstance(ctx.tree.parent(n), ast.Attribute)
                and ctx.tree.parent(n).value is n
                and ctx.tree.parent(n).attr == "run_until_complete"
            )
        ]
        if other_uses:
            builder = ctx.emit(self, node)
            builder.check(
                f"`{recv.id}` is used elsewhere (`set_event_loop`, `close`, ...); `asyncio.run` creates, closes, and restores the loop itself",
                verified_by="reading",
            )
            return
        if len(node.args) != 1 or node.keywords:
            ctx.reject(node, "`run_until_complete` is not called with a single coroutine")
            return
        plan = _plan(ctx, node.func, "asyncio.run", rewritten=(node,))
        if plan is None:
            return
        span = ctx.span(node)
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (
                    Edit(
                        span.start.offset,
                        span.end.offset,
                        f"{plan.spelling}({ctx.segment(node.args[0])})",
                    ),
                ),
                import_fixes=plan.import_fixes,
            ),
        )


@rule
class AsyncioGetEventLoop(Rule):
    """``asyncio.get_event_loop()`` outside a running loop -> ``asyncio.run()`` / ``get_running_loop()``."""

    id = "asyncio-get-event-loop"
    roots = (ast.Call,)
    needles = ("get_event_loop",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or ctx.resolves_to(node.func, "asyncio.get_event_loop") is not Tri.YES
        ):
            return
        if ctx.in_async_function(node):
            ctx.reject(
                node,
                "inside a coroutine `get_event_loop()` returns the running loop (use `get_running_loop()` for clarity)",
            )
            return
        builder = ctx.emit(self, node)
        builder.check(
            "use `asyncio.run(...)` at the top level or `asyncio.get_running_loop()` inside a coroutine; since Python 3.14 this raises `RuntimeError` without a running loop",
            verified_by="reading",
        )


@rule
class AsyncioPolicies(Rule):
    """``asyncio.get_event_loop_policy()`` / ``set_event_loop_policy(...)`` -> ``asyncio.run(..., loop_factory=...)`` (3.12)."""

    id = "asyncio-policies"
    roots = (ast.Call, ast.Attribute)
    needles = ()
    any_needles = ("event_loop_policy", "EventLoopPolicy")

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        target = node.func if isinstance(node, ast.Call) else node
        name = dotted_name(target) if isinstance(target, (ast.Name, ast.Attribute)) else None
        if name is None:
            return
        if (
            ctx.resolves_to(
                target,
                "asyncio.get_event_loop_policy",
                "asyncio.set_event_loop_policy",
                "asyncio.DefaultEventLoopPolicy",
                "asyncio.WindowsSelectorEventLoopPolicy",
                "asyncio.WindowsProactorEventLoopPolicy",
            )
            is not Tri.YES
        ):
            return
        ctx.emit(self, node).check(
            "the asyncio policy system is deprecated since Python 3.14 (removed in 3.16); pass `loop_factory=` to `asyncio.run()` / `asyncio.Runner`",
            verified_by="reading",
        )


@rule
class AsyncioIsCoroutineFunction(Rule):
    """``asyncio.iscoroutinefunction(f)`` -> ``inspect.iscoroutinefunction(f)`` (deprecated since 3.14)."""

    id = "asyncio-iscoroutinefunction"
    roots = (ast.Call,)
    needles = ("iscoroutinefunction",)

    def check(self, ctx: FileContext) -> None:
        from python_modernize.rules._util import grouped_plans

        findings = [
            n
            for n in ast.walk(ctx.tree.tree)
            if isinstance(n, ast.Call)
            and ctx.resolves_to(n.func, "asyncio.iscoroutinefunction") is Tri.YES
        ]
        for finding, symbol, plan in grouped_plans(
            ctx,
            findings,
            symbol_of=lambda f: f.func,
            target_of=lambda binding, path: (
                "inspect.iscoroutinefunction" if path == "asyncio.iscoroutinefunction" else None
            ),
        ):
            span = ctx.span(symbol)
            ctx.emit(
                self,
                finding,
                suggestion=_sub(
                    ctx,
                    finding,
                    (Edit(span.start.offset, span.end.offset, plan.spelling),),
                    import_fixes=plan.import_fixes,
                ),
            )


@rule
class DatetimeUtcnow(Rule):
    """``datetime.utcnow()`` -> ``datetime.now(UTC)`` (deprecated since 3.12; returns aware datetimes)."""

    id = "datetime-utcnow"
    roots = (ast.Call,)
    needles = ()
    any_needles = ("utcnow", "utcfromtimestamp")

    def check(self, ctx: FileContext) -> None:
        from python_modernize.engine.rule import ImportFix

        findings = [
            n
            for n in ast.walk(ctx.tree.tree)
            if isinstance(n, ast.Call)
            and ctx.resolves_to(
                n.func,
                "datetime.utcnow",
                "datetime.datetime.utcnow",
                "datetime.utcfromtimestamp",
                "datetime.datetime.utcfromtimestamp",
            )
            is Tri.YES
        ]
        for finding in findings:
            if finding.keywords:
                ctx.reject(finding, "call uses keyword arguments")
                continue
            resolution = ctx.resolve(finding.func)
            is_utcnow = resolution is not None and resolution.path.endswith("utcnow")
            if not is_utcnow and len(finding.args) != 1:
                ctx.reject(finding, "`utcfromtimestamp` is not called with a single timestamp")
                continue
            target = "datetime.now" if is_utcnow else "datetime.fromtimestamp"
            plan = sugg.plan_new_symbol(ctx, target, at=finding) or sugg.SymbolPlan(target, ())
            utc_plan = sugg.plan_new_symbol(ctx, "datetime.UTC", at=finding) or sugg.SymbolPlan(
                "datetime.UTC", ()
            )
            args = "" if is_utcnow else ctx.segment(finding.args[0])
            text = f"{plan.spelling}({', '.join(a for a in (args, utc_plan.spelling) if a)})"
            fixes = [*plan.import_fixes, *utc_plan.import_fixes]
            if resolution is not None and resolution.binding.kind == "from-import":
                refs = ctx.references(resolution.binding, resolution.binding.name)
                if all(any(ctx.span(f).contains(ctx.span(r)) for f in findings) for r in refs):
                    fixes.append(ImportFix(resolution.binding, resolution.binding.name, "remove"))
            span = ctx.span(finding)
            builder = ctx.emit(
                self,
                finding,
                suggestion=_sub(
                    ctx,
                    finding,
                    (Edit(span.start.offset, span.end.offset, text),),
                    import_fixes=tuple(fixes),
                ),
            )
            builder.check(
                "`utcnow()` returns naive datetimes while `now(UTC)` returns aware ones; audit comparisons with naive datetimes",
                verified_by="build",
            )


def path_of(ctx: FileContext, call: ast.Call) -> str:
    resolution = ctx.resolve(call.func)
    return resolution.path if resolution else ""


# ----------------------------------------------------------------------------------------
# security / safety
# ----------------------------------------------------------------------------------------


@rule
class TarExtractionFilter(Rule):
    """``tarfile.extractall(path)`` without ``filter=`` -> ``filter=\"data\"`` (PEP 706, 3.12 / default in 3.14)."""

    id = "tar-extraction-filter"
    roots = (ast.Call,)
    needles = ("extract",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr not in ("extractall", "extract")
        ):
            return
        if keyword_arg(node, "filter") is not None:
            ctx.reject(node, "a `filter=` keyword is already present")
            return
        span = ctx.span(node)
        args = ", ".join(
            [
                *(ctx.segment(a) for a in node.args),
                *(
                    f"{kw.arg}={ctx.segment(kw.value)}" if kw.arg else f"**{ctx.segment(kw.value)}"
                    for kw in node.keywords
                ),
            ]
        )
        sep = ", " if args else ""
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (
                    Edit(
                        span.start.offset,
                        span.end.offset,
                        f'{ctx.segment(node.func)}({args}{sep}filter="data")',
                    ),
                ),
            ),
        )
        builder.check(
            "verify the receiver is a `tarfile.TarFile`; the `data` filter rejects absolute paths, links escaping the destination, and device files",
            verified_by="reading",
        )


@rule
class PEP765FinallyControlFlow(Rule):
    """``return``/``break``/``continue`` leaving a ``finally`` block (PEP 765, SyntaxWarning in 3.14)."""

    id = "pep765-finally-control-flow"
    roots = (ast.Try,)
    needles = ("finally",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Try) or not node.finalbody:
            return
        final_nodes = {id(n) for stmt in node.finalbody for n in ast.walk(stmt)}
        for stmt in node.finalbody:
            for sub in _walk_no_scopes(stmt):
                if isinstance(sub, (ast.Return, ast.Break, ast.Continue)):
                    if isinstance(sub, (ast.Break, ast.Continue)):
                        loop = ctx.tree.nearest(sub, (ast.For, ast.AsyncFor, ast.While))
                        if loop is not None and id(loop) in final_nodes:
                            continue  # targets a loop that lives inside the ``finally`` body
                    ctx.emit(self, sub).check(
                        "moving the statement out of `finally` preserves the exception/return it would otherwise discard; "
                        "PEP 765 makes this a `SyntaxWarning` in 3.14 and a `SyntaxError` in a future release",
                        verified_by="reading",
                    )
                    return


def _walk_no_scopes(root: ast.AST):
    """Walk without descending into nested functions / lambdas / classes (their control flow is separate)."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))


# ----------------------------------------------------------------------------------------
# small exact renames
# ----------------------------------------------------------------------------------------


@rule
class CalendarConstants(Rule):
    """``calendar.January`` -> ``calendar.JANUARY`` (deprecated aliases since 3.12)."""

    id = "calendar-constants"
    roots = (ast.Attribute,)
    needles = ("calendar",)

    _MONTHS: ClassVar[dict[str, str]] = {
        "January": "JANUARY",
        "February": "FEBRUARY",
        "March": "MARCH",
        "April": "APRIL",
        "May": "MAY",
        "June": "JUNE",
        "July": "JULY",
        "August": "AUGUST",
        "September": "SEPTEMBER",
        "October": "OCTOBER",
        "November": "NOVEMBER",
        "December": "DECEMBER",
    }

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Attribute) or node.attr not in self._MONTHS:
            return
        if ctx.resolves_to(node, f"calendar.{node.attr}") is not Tri.YES:
            return
        span = ctx.span(node)
        text = ctx.segment(node)
        new = text[: -len(node.attr)] + self._MONTHS[node.attr]
        ctx.emit(
            self, node, suggestion=_sub(ctx, node, (Edit(span.start.offset, span.end.offset, new),))
        )


@rule
class MimetypesGuessFileType(Rule):
    """``mimetypes.guess_type(path)[0]`` -> ``mimetypes.guess_file_type(path)`` (3.13)."""

    id = "mimetypes-guess-file-type"
    roots = (ast.Subscript,)
    needles = ("guess_type",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Subscript)
            or not isinstance(node.value, ast.Call)
            or ctx.resolves_to(node.value.func, "mimetypes.guess_type") is not Tri.YES
        ):
            return
        sl = node.slice
        if not (isinstance(sl, ast.Constant) and type(sl.value) is int and sl.value == 0):
            return
        call = node.value
        args = ", ".join(
            [
                *(ctx.segment(a) for a in call.args),
                *(
                    f"{kw.arg}={ctx.segment(kw.value)}" if kw.arg else f"**{ctx.segment(kw.value)}"
                    for kw in call.keywords
                ),
            ]
        )
        span = ctx.span(node)
        callee_text = ctx.segment(call.func)
        prefix = callee_text[: -len("guess_type")]
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, f"{prefix}guess_file_type({args})"),),
            ),
        )


@rule
class HeapqMaxPrivate(Rule):
    """``heapq._heapify_max(h)`` -> ``heapq.heapify_max(h)`` (public since 3.14)."""

    id = "heapq-max-private"
    roots = (ast.Attribute, ast.Name)
    needles = ("heapq",)
    any_needles = (
        "_heapify_max",
        "_heappush_max",
        "_heappop_max",
        "_heapreplace_max",
        "_heappushpop_max",
    )

    _NAMES: ClassVar[dict[str, str]] = {
        "_heapify_max": "heapify_max",
        "_heappush_max": "heappush_max",
        "_heappop_max": "heappop_max",
        "_heapreplace_max": "heapreplace_max",
        "_heappushpop_max": "heappushpop_max",
    }

    def check(self, ctx: FileContext) -> None:
        from python_modernize.rules._util import grouped_plans

        findings = []
        for node in ast.walk(ctx.tree.tree):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                continue
            if not isinstance(node, (ast.Name, ast.Attribute)):
                continue
            resolution = ctx.resolve(node)
            if (
                resolution is None
                or not resolution.path.startswith("heapq.")
                or resolution.path.rsplit(".", 1)[1] not in self._NAMES
            ):
                continue
            findings.append(node)
        for finding, symbol, plan in grouped_plans(
            ctx,
            findings,
            symbol_of=lambda f: f,
            target_of=lambda binding, path: "heapq." + self._NAMES[path.rsplit(".", 1)[1]],
        ):
            span = ctx.span(symbol)
            ctx.emit(
                self,
                finding,
                suggestion=_sub(
                    ctx,
                    finding,
                    (Edit(span.start.offset, span.end.offset, plan.spelling),),
                    import_fixes=plan.import_fixes,
                ),
            )


@rule
class PickleProtocol(Rule):
    """``pickle.dumps(x, protocol=4)`` -> ``pickle.dumps(x)`` (default protocol 5 since 3.8)."""

    id = "pickle-protocol"
    roots = (ast.Call,)
    needles = ("protocol",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Call):
            return
        name = dotted_name(node.func)
        if name not in (
            "pickle.dumps",
            "pickle.dump",
            "pickle.Pickler",
            "pickle.pickle.Pickler",
            "cPickle.dumps",
        ):
            return
        if (
            ctx.resolves_to(node.func, "pickle.dumps", "pickle.dump", "pickle.Pickler")
            is not Tri.YES
        ):
            return
        kw = keyword_arg(node, "protocol")
        if kw is None:
            ctx.reject(node, "`protocol` is not passed as a keyword argument")
            return
        if not (
            isinstance(kw.value, ast.Constant)
            and type(kw.value.value) is int
            and kw.value.value <= 4
        ):
            ctx.reject(node, "`protocol` is not an integer literal <= 4")
            return
        ctx.span(node)
        edits: list[Edit] = []
        kw_span = ctx.span(kw)
        # remove ", protocol=4" or "protocol=4, "
        line_start = ctx.smap.line_span(kw_span.start.line)[0]
        before = ctx.source[line_start : kw_span.start.offset]
        if before.rstrip().endswith(","):
            comma = ctx.source.rfind(",", line_start, kw_span.start.offset)
            edits.append(Edit(comma, kw_span.end.offset, ""))
        else:
            after = ctx.source[kw_span.end.offset : ctx.smap.line_span(kw_span.end.line)[1]]
            if after.lstrip().startswith(","):
                edits.append(
                    Edit(
                        kw_span.start.offset,
                        kw_span.end.offset + len(after) - len(after.lstrip()) + 1,
                        "",
                    )
                )
            else:
                edits.append(Edit(kw_span.start.offset, kw_span.end.offset, ""))
        builder = ctx.emit(
            self,
            node,
            span=ctx.span(kw),
            suggestion=_sub(
                ctx,
                node,
                tuple(edits),
                message=f"drop `protocol={kw.value.value}` (protocol 5 is the default since Python 3.8)",
            ),
        )
        builder.check(
            "protocol 5 is the default since Python 3.8; readers on older interpreters cannot load it",
            verified_by="reading",
        )


@rule
class FunctoolsPartialMethod(Rule):
    """Class-level ``f = functools.partial(...)`` -> ``staticmethod(functools.partial(...))`` (3.14 binds ``self``)."""

    id = "functools-partial-method"
    roots = (ast.Assign, ast.AnnAssign)
    needles = ("partial",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        if (
            not isinstance(value, ast.Call)
            or ctx.resolves_to(value.func, "functools.partial", "functools.partialmethod")
            is not Tri.YES
        ):
            return
        if ctx.resolves_to(value.func, "functools.partialmethod") is Tri.YES:
            return
        if not ctx.in_class_body(node):
            return
        vspan = ctx.span(value)
        builder = ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (
                    Edit(
                        vspan.start.offset, vspan.end.offset, f"staticmethod({ctx.segment(value)})"
                    ),
                ),
            ),
        )
        builder.check(
            "since Python 3.14 `functools.partial` is a method descriptor: a bare class attribute receives ``self``; keep it un-wrapped if that is intended",
            verified_by="build",
        )


@rule
class UnittestAssertStartsWith(Rule):
    """``self.assertTrue(x.startswith(y))`` -> ``self.assertStartsWith(x, y)`` (3.14)."""

    id = "unittest-assert-startswith"
    roots = (ast.Call,)
    needles = ()
    any_needles = ("assertTrue", "assertFalse")

    _MAP: ClassVar[dict[str, tuple[str, str]]] = {
        "startswith": ("assertStartsWith", "assertNotStartsWith"),
        "endswith": ("assertEndsWith", "assertNotEndsWith"),
    }

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr not in ("assertTrue", "assertFalse")
        ):
            return
        if (
            not isinstance(node.func.value, ast.Name)
            or node.func.value.id != "self"
            or len(node.args) != 1
            or node.keywords
        ):
            return
        if not (ctx.in_test_file() or ctx.in_testcase_class(node)):
            return
        inner = node.args[0]
        if (
            not isinstance(inner, ast.Call)
            or not isinstance(inner.func, ast.Attribute)
            or inner.func.attr not in self._MAP
            or len(inner.args) != 1
            or inner.keywords
        ):
            return
        names = self._MAP[inner.func.attr]
        new_name = names[0] if node.func.attr == "assertTrue" else names[1]
        span = ctx.span(node)
        recv = ctx.segment(inner.func.value)
        arg = ctx.segment(inner.args[0])
        if not isinstance(
            inner.func.value, (ast.Name, ast.Attribute, ast.Constant, ast.Call, ast.Subscript)
        ):
            recv = f"({recv})"
        ctx.emit(
            self,
            node,
            suggestion=_sub(
                ctx,
                node,
                (Edit(span.start.offset, span.end.offset, f"self.{new_name}({recv}, {arg})"),),
            ),
        )


@rule
class HashlibFileDigest(Rule):
    """chunked ``read`` + ``update`` loop -> ``hashlib.file_digest(f, \"sha256\")`` (3.11)."""

    id = "hashlib-file-digest"
    roots = (ast.For,)
    needles = ("update",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.For) or len(node.body) != 1:
            return
        stmt = node.body[0]
        if (
            not isinstance(stmt, ast.Expr)
            or not isinstance(stmt.value, ast.Call)
            or not isinstance(stmt.value.func, ast.Attribute)
            or stmt.value.func.attr != "update"
        ):
            return
        ctx.emit(self, node).check(
            'verify the loop hashes every chunk of a file object; `hashlib.file_digest(fileobj, "sha256")` reads in bounded memory and returns the digest',
            verified_by="reading",
        )


@rule
class PathlibIsRelativeTo(Rule):
    """``try: p.relative_to(root) except ValueError:`` -> ``p.is_relative_to(root)`` (3.9)."""

    id = "pathlib-is-relative-to"
    roots = (ast.Try,)
    needles = ("relative_to",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Try) or node.finalbody:
            return
        if not any(
            isinstance(h.type, ast.Name) and h.type.id == "ValueError" for h in node.handlers
        ):
            return
        calls = [
            stmt.value
            for stmt in node.body
            if isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Attribute)
            and stmt.value.func.attr == "relative_to"
            and len(stmt.value.args) == 1
            and not stmt.value.keywords
        ]
        if not calls:
            ctx.reject(
                node,
                "`relative_to()` results are used (assigned / returned), so the `try` cannot become a boolean check",
            )
            return
        ctx.emit(self, calls[0]).check(
            "`p.is_relative_to(root)` returns a bool without raising; the `try`/`except ValueError` disappears",
            verified_by="reading",
        )


@rule
class ContextlibChdir(Rule):
    """``old = os.getcwd(); os.chdir(x); ... os.chdir(old)`` -> ``with contextlib.chdir(x):`` (3.11)."""

    id = "contextlib-chdir"
    roots = (ast.Try,)
    needles = ("chdir",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if not isinstance(node, ast.Try) or not node.finalbody:
            return
        final_calls = [
            n
            for n in ast.walk(ast.Module(body=node.finalbody, type_ignores=[]))
            if isinstance(n, ast.Call) and ctx.resolves_to(n.func, "os.chdir") is Tri.YES
        ]
        body_calls = [
            n
            for n in ast.walk(ast.Module(body=node.body, type_ignores=[]))
            if isinstance(n, ast.Call) and ctx.resolves_to(n.func, "os.chdir") is Tri.YES
        ]
        if not final_calls or not body_calls:
            return
        ctx.emit(self, body_calls[0]).check(
            "`contextlib.chdir(path)` restores the previous working directory on exit, including on exceptions",
            verified_by="reading",
        )
