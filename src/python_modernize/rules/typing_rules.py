"""``typing`` modernization rules (PEP 585 / PEP 604 / ``typing_extensions`` mirrors)."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from python_modernize.engine.astutil import dotted_name
from python_modernize.engine.context import Tri
from python_modernize.engine.rule import Edit, Rule, Suggestion, rule
from python_modernize.engine.scopes import Binding
from python_modernize.engine.version import Version

if TYPE_CHECKING:
    from python_modernize.engine.context import FileContext

# PEP 585 / PEP 585-era aliases: typing name -> (builtin or module path, leaf, minimum Python).
_GENERIC_BUILTINS: dict[str, tuple[str, str]] = {
    "List": ("", "list"),
    "Dict": ("", "dict"),
    "Set": ("", "set"),
    "FrozenSet": ("", "frozenset"),
    "Tuple": ("", "tuple"),
    "Type": ("", "type"),
    "Deque": ("collections", "deque"),
    "DefaultDict": ("collections", "defaultdict"),
    "OrderedDict": ("collections", "OrderedDict"),
    "Counter": ("collections", "Counter"),
    "ChainMap": ("collections", "ChainMap"),
}
_ABCS = (
    "Mapping",
    "MutableMapping",
    "Sequence",
    "MutableSequence",
    "Set",
    "MutableSet",
    "Iterable",
    "Iterator",
    "Generator",
    "Awaitable",
    "Coroutine",
    "AsyncIterable",
    "AsyncIterator",
    "AsyncGenerator",
    "Reversible",
    "Hashable",
    "Sized",
    "Container",
    "KeysView",
    "ItemsView",
    "ValuesView",
    "Callable",
    "Collection",
    "Buffer",
)
_TYPING_REEXPORTS: dict[str, tuple[str, str]] = {
    **{name: ("collections.abc", name) for name in _ABCS},
    "Pattern": ("re", "Pattern"),
    "Match": ("re", "Match"),
    "ContextManager": ("contextlib", "AbstractContextManager"),
    "AsyncContextManager": ("contextlib", "AbstractAsyncContextManager"),
}


def _tuple_ok(ctx: FileContext, node: ast.Subscript) -> bool:
    sl = node.slice
    if isinstance(sl, ast.Tuple) and not sl.elts:
        return ctx.py_min >= Version((3, 11))
    return True


class _TypingAliasBase(Rule):
    """Shared grouped rewriting for ``typing`` aliases (PEP 585 / ``Text``)."""

    roots = ()

    def _tables(self, leaf: str) -> tuple[str, str] | None:
        raise NotImplementedError

    def _check(self, ctx: FileContext) -> None:
        from python_modernize.engine.rule import Edit
        from python_modernize.rules._util import grouped_plans

        findings: list[ast.AST] = []
        for node in ast.walk(ctx.tree.tree):
            if not isinstance(node, (ast.Name, ast.Attribute)):
                continue
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                continue
            resolution = ctx.resolve(node)
            if resolution is None or not resolution.path.startswith("typing."):
                continue
            leaf = resolution.path.rsplit(".", 1)[1]
            if self._tables(leaf) is None:
                continue
            parent = ctx.tree.parent(node)
            if isinstance(parent, ast.Subscript) and parent.value is node:
                if isinstance(self, TypingGenericBuiltin) and not _tuple_ok(ctx, parent):
                    ctx.reject(
                        parent,
                        "`tuple[()]` requires Python 3.11; keep `typing.Tuple[()]` on older versions",
                    )
                    continue
                findings.append(parent)
            elif ctx.in_annotation(node) and not (isinstance(parent, (ast.Import, ast.ImportFrom))):
                findings.append(node)
        for finding, symbol, plan in grouped_plans(
            ctx,
            findings,
            symbol_of=lambda f: f.value if isinstance(f, ast.Subscript) else f,
            target_of=lambda binding, path: self._target(path),
        ):
            span = ctx.span(symbol)
            edit = Edit(span.start.offset, span.end.offset, plan.spelling)
            holes: tuple[tuple[int, int], ...] = ()
            if isinstance(finding, ast.Subscript):
                full = ctx.span(finding)
                holes = ((span.end.offset, full.end.offset),)
            ctx.emit(
                self,
                finding,
                suggestion=Suggestion(
                    edits=(edit,), preserved_holes=holes, import_fixes=plan.import_fixes
                ),
            )

    def _target(self, path: str) -> str | None:
        leaf = path.rsplit(".", 1)[1]
        hit = self._tables(leaf)
        if hit is None:
            return None
        module, new_leaf = hit
        return f"{module}.{new_leaf}" if module else new_leaf


@rule
class TypingGenericBuiltin(_TypingAliasBase):
    """``typing.List[int]`` -> ``list[int]`` (PEP 585); ``typing.Mapping`` -> ``collections.abc.Mapping``."""

    id = "typing-generic-builtin"
    needles = ("typing",)
    any_needles = (
        "List",
        "Dict",
        "Set",
        "FrozenSet",
        "Tuple",
        "Type",
        "Deque",
        "DefaultDict",
        "OrderedDict",
        "Counter",
        "ChainMap",
        "Mapping",
        "MutableMapping",
        "Sequence",
        "MutableSequence",
        "Iterable",
        "Iterator",
        "Generator",
        "Callable",
        "Awaitable",
        "Coroutine",
        "AsyncIterable",
        "AsyncIterator",
        "AsyncGenerator",
        "Reversible",
        "Hashable",
        "Sized",
        "Container",
        "KeysView",
        "ItemsView",
        "ValuesView",
        "Collection",
        "Pattern",
        "Match",
        "ContextManager",
    )

    def check(self, ctx: FileContext) -> None:
        self._check(ctx)

    def _tables(self, leaf: str) -> tuple[str, str] | None:
        if leaf in _GENERIC_BUILTINS:
            return _GENERIC_BUILTINS[leaf]
        return _TYPING_REEXPORTS.get(leaf)


@rule
class TypingText(_TypingAliasBase):
    """``typing.Text`` -> ``str`` (deprecated alias since 3.12)."""

    id = "typing-text"
    needles = ("Text",)

    def check(self, ctx: FileContext) -> None:
        self._check(ctx)

    def _tables(self, leaf: str) -> tuple[str, str] | None:
        return ("", "str") if leaf == "Text" else None


class _UnionBase(Rule):
    """Shared PEP 604 rewriting for ``Optional[X]`` / ``Union[X, ...]`` with import cleanup."""

    roots = ()
    _ALIAS = ""

    def check(self, ctx: FileContext) -> None:
        nodes = [
            n
            for n in ast.walk(ctx.tree.tree)
            if isinstance(n, ast.Subscript) and self._is_alias(ctx, n)
        ]
        by_binding: dict[int, tuple[Binding, list[ast.AST]]] = {}
        for node in nodes:
            resolution = ctx.resolve(node.value)
            if resolution is not None:
                by_binding.setdefault(id(resolution.binding), (resolution.binding, []))[1].append(
                    node
                )
        covered_bindings: set[int] = set()
        for key, (binding, members) in by_binding.items():
            refs = ctx.references(binding, binding.name)
            spans = [ctx.span(m) for m in members]
            if all(any(sp.contains(ctx.span(r)) for sp in spans) for r in refs):
                covered_bindings.add(key)
        for node in nodes:
            self._match(ctx, node, covered_bindings)

    def _is_alias(self, ctx: FileContext, node: ast.Subscript) -> bool:
        value = node.value
        if (
            not isinstance(value, (ast.Name, ast.Attribute))
            or dotted_name(value) is None
            or not dotted_name(value).endswith(self._ALIAS)
        ):
            return False
        return ctx.resolves_to(value, f"typing.{self._ALIAS}") is Tri.YES

    def _match(self, ctx: FileContext, node: ast.Subscript, covered_bindings: set[int]) -> None:
        items = _items(node)
        if items is None or not items:
            ctx.reject(
                node, f"`{self._ALIAS}[...]` needs explicit type arguments without star-unpacking"
            )
            return
        texts: list[str] = []
        for item in items:
            text = self._item_text(ctx, item)
            if text is None:
                ctx.reject(node, f"cannot flatten `{ctx.segment(item)}` inside the union")
                return
            texts.append(text)
        if self._ALIAS == "Optional":
            if len(items) != 1:
                ctx.reject(node, "`Optional[...]` must have exactly one type argument")
                return
            texts.append("None")
        span = ctx.span(node)
        fixes: tuple = ()
        resolution = ctx.resolve(node.value)
        if resolution is not None and id(resolution.binding) in covered_bindings:
            from python_modernize.engine.rule import ImportFix

            fixes = (ImportFix(resolution.binding, resolution.binding.name, "remove"),)
        ctx.emit(
            self,
            node,
            suggestion=Suggestion(
                edits=(Edit(span.start.offset, span.end.offset, " | ".join(texts)),),
                import_fixes=fixes,
            ),
        )

    def _item_text(self, ctx: FileContext, item: ast.AST, depth: int = 0) -> str | None:
        # Flatten nested ``Union[...]`` so a single pass produces the fully modern form.
        if (
            depth < 8
            and isinstance(item, ast.Subscript)
            and ctx.resolves_to(item.value, "typing.Union") is Tri.YES
        ):
            inner = _items(item)
            if inner is None:
                return None
            parts = []
            for sub in inner:
                text = self._item_text(ctx, sub, depth + 1)
                if text is None:
                    return None
                parts.append(text)
            return " | ".join(parts)
        text = ctx.segment(item)
        if not isinstance(item, (ast.Name, ast.Attribute, ast.Subscript, ast.Call, ast.Constant)):
            text = f"({text})"
        return text


@rule
class TypingOptional(_UnionBase):
    id = "typing-optional"
    needles = ("Optional",)
    _ALIAS = "Optional"


@rule
class TypingUnion(_UnionBase):
    id = "typing-union"
    needles = ("Union",)
    _ALIAS = "Union"


def _items(node: ast.Subscript) -> list[ast.AST] | None:
    """Type arguments of ``X[a, b]``; ``None`` for star-unpacked args (``X[*ts]``)."""
    sl = node.slice
    if isinstance(sl, ast.Tuple):
        if any(isinstance(e, ast.Starred) for e in sl.elts):
            return None
        return list(sl.elts)
    if isinstance(sl, ast.Starred):
        return None
    return [sl]


# ``typing_extensions`` names that are re-exported by ``typing`` from the listed version on.
_EXTENSIONS_MIRRORS: dict[str, tuple[int, int]] = {
    "Literal": (3, 8),
    "Final": (3, 8),
    "Protocol": (3, 8),
    "TypedDict": (3, 8),
    "get_origin": (3, 8),
    "get_args": (3, 8),
    "Annotated": (3, 9),
    "TypeAlias": (3, 10),
    "ParamSpec": (3, 10),
    "Concatenate": (3, 10),
    "TypeGuard": (3, 10),
    "is_typeddict": (3, 10),
    "Self": (3, 11),
    "LiteralString": (3, 11),
    "Never": (3, 11),
    "assert_type": (3, 11),
    "assert_never": (3, 11),
    "reveal_type": (3, 11),
    "TypeVarTuple": (3, 11),
    "Unpack": (3, 11),
    "dataclass_transform": (3, 11),
    "get_overloads": (3, 11),
    "Required": (3, 11),
    "NotRequired": (3, 11),
    "override": (3, 12),
    "TypeAliasType": (3, 12),
    "TypeIs": (3, 13),
    "ReadOnly": (3, 13),
    "NoDefault": (3, 13),
    "get_protocol_members": (3, 13),
    "is_protocol": (3, 13),
    "deprecated": (3, 13),
}


@rule
class TypingExtensionsMirror(Rule):
    """``from typing_extensions import Self`` -> ``from typing import Self`` once the floor allows it."""

    id = "typing-extensions-mirror"
    roots = (ast.ImportFrom,)
    needles = ("typing_extensions",)

    def match(self, ctx: FileContext, node: ast.AST) -> None:
        if (
            not isinstance(node, ast.ImportFrom)
            or node.level != 0
            or node.module not in ("typing_extensions", "typing_extensions.extensions")
        ):
            return
        if isinstance(ctx.tree.parent(node), ast.If) and ctx.resolver.in_type_checking_block(node):
            pass
        movable: list[tuple[ast.alias, str]] = []
        for alias in node.names:
            if alias.name == "*":
                ctx.reject(node, "cannot rewrite `from typing_extensions import *`")
                return
            floor = _EXTENSIONS_MIRRORS.get(alias.name)
            if floor is None:
                ctx.reject(node, f"`typing_extensions.{alias.name}` has no stdlib mirror")
                return
            if ctx.py_min < _v(floor):
                ctx.reject(
                    node,
                    f"`typing.{alias.name}` requires Python {floor[0]}.{floor[1]}, but the package supports Python {ctx.py_min}",
                )
                return
            target = "warnings.deprecated" if alias.name == "deprecated" else f"typing.{alias.name}"
            movable.append((alias, target))
        modules = {target.rsplit(".", 1)[0] for _, target in movable}
        if len(modules) != 1:
            ctx.reject(node, "names come from more than one stdlib module; split the import first")
            return
        module = modules.pop()
        start = ctx.span(node).start.offset
        line_end = ctx.source.find("\n", start)
        line_end = len(ctx.source) if line_end == -1 else line_end
        line = ctx.source[start:line_end]
        old_module = (
            "typing_extensions.extensions"
            if "typing_extensions.extensions" in line
            else "typing_extensions"
        )
        idx = line.find(old_module)
        if idx == -1:
            return
        edit = Edit(start + idx, start + idx + len(old_module), module)
        new_line = line[:idx] + module + line[idx + len(old_module) :]
        ctx.emit(
            self,
            node,
            suggestion=Suggestion(edits=(edit,), kind="module", display=new_line.strip()),
        )


def _v(floor: tuple[int, int]) -> Version:
    return Version(floor)
