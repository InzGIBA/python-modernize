"""Lexical scope tree and static name resolution (the ``scope/resolve.rs`` of the Python family).

Rules must be able to say *"this expression is ``functools.lru_cache``"* no matter how the
module was imported (``import functools as ft`` / ``from functools import lru_cache`` /
``from functools import lru_cache as cached``) and must stay silent when a local binding
shadows the name (``def f(functools): ...``).  :class:`Resolver` builds one :class:`Scope`
per function / module (class bodies are consulted only for lookups that *start* in them,
matching Python's scoping rules) and resolves ``Name`` / ``Attribute`` chains to fully
qualified dotted paths.

Resolution is intentionally conservative: anything it cannot prove (star-imports,
``global`` names, re-exports through arbitrary expressions, relative imports when the
module's own dotted name is unknown) resolves to ``None``, which rules treat as "not a
match" rather than guessing.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

from python_modernize.engine.astutil import Tree, attribute_chain_base, dotted_name

BindingKind = Literal["import", "from-import", "local", "unknown", "nonlocal"]

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_SCOPE_NODES = (*_FUNCTION_NODES, ast.ClassDef)
_TYPE_CHECKING_MODULES = frozenset({"typing", "typing_extensions"})


@dataclass(frozen=True, slots=True)
class Binding:
    """What a local name is bound to in one scope."""

    name: str
    kind: BindingKind
    module: str | None = None  # ``import a.b`` -> ``a.b``; ``from a.b import x`` -> ``a.b``
    attr: str | None = None  # the imported leaf for ``from`` imports (never the local alias)
    level: int = 0  # relative-import level (``from .. import x`` -> 2)
    node: ast.stmt | None = None  # the ``Import`` / ``ImportFrom`` statement

    @property
    def is_import(self) -> bool:
        return self.kind in ("import", "from-import")


@dataclass(slots=True)
class Scope:
    """Bindings introduced directly by one function (or module) body."""

    root: ast.AST
    parent: Scope | None
    kind: Literal["module", "function", "lambda", "class"]
    bindings: dict[str, Binding] = field(default_factory=dict)
    has_star_import: bool = False


@dataclass(frozen=True, slots=True)
class Resolution:
    """A proven fully-qualified dotted path for a ``Name`` / ``Attribute`` chain."""

    path: str
    binding: Binding
    # How the *root name* of the chain is spelled in source and what it stands for, so the
    # suggestion SDK can rewrite the reference without inventing names that are not in scope.
    root: str
    tail: tuple[str, ...]  # attribute segments after the root name


@dataclass(frozen=True, slots=True)
class _ImportedRef:
    """Location of one imported alias inside an import statement (for import cleanup edits)."""

    stmt: ast.stmt
    index: int  # index into ``names`` of the ``Import`` / ``ImportFrom`` node
    alias: ast.alias


class Resolver:
    """Builds scopes lazily and answers "what does this name mean here?"."""

    __slots__ = ("_resolution_cache", "_scopes", "is_package", "module_name", "tree")

    def __init__(
        self, tree: Tree, module_name: str | None = None, *, is_package: bool = False
    ) -> None:
        self.tree = tree
        self.module_name = module_name
        self.is_package = is_package
        self._scopes: dict[int, Scope] = {}
        self._resolution_cache: dict[tuple[int, str], Binding | None] = {}

    # -- scopes --------------------------------------------------------------------------
    def scope_for(self, node: ast.AST) -> Scope:
        """The scope a node's *free names* are looked up in (the nearest function or the module)."""
        root = self.tree.scope_root(node)
        return self._scope_of(root)

    def chain_for(self, node: ast.AST) -> list[Scope]:
        """Scopes to consult, nearest first.  Class scopes are skipped once a function boundary separates them."""
        chain: list[Scope] = []
        crossed_function = False
        root = node
        while True:
            if isinstance(root, ast.Module):
                chain.append(self._scope_of(root))
                break
            if isinstance(root, _SCOPE_NODES):
                if isinstance(root, _FUNCTION_NODES):
                    chain.append(self._scope_of(root))
                    crossed_function = True
                elif not crossed_function:
                    chain.append(self._scope_of(root))
            parent = self.tree.parent(root)
            if parent is None:
                chain.append(self._scope_of(self.tree.tree))
                break
            root = parent
        return chain

    def _scope_of(self, root: ast.AST) -> Scope:
        cached = self._scopes.get(id(root))
        if cached is not None:
            return cached
        if isinstance(root, ast.Module):
            scope = Scope(root, None, "module")
        else:
            parent_root = _enclosing_scope_root(self.tree, root)
            parent = self._scope_of(parent_root)
            kind: Literal["function", "lambda", "class"]
            if isinstance(root, ast.Lambda):
                kind = "lambda"
            elif isinstance(root, ast.ClassDef):
                kind = "class"
            else:
                kind = "function"
            scope = Scope(root, parent, kind)
        self._scopes[id(root)] = scope  # register before walking so recursion terminates
        self._populate(scope)
        return scope

    def _populate(self, scope: Scope) -> None:
        root = scope.root
        if isinstance(root, ast.Module):
            for stmt in root.body:
                self._bind_statement(scope, stmt, descend=True)
        elif isinstance(root, ast.Lambda):
            _bind_args(scope, root.args)
        elif isinstance(root, ast.ClassDef):
            # Decorators are evaluated in the *enclosing* scope; bases may bind via walrus.
            for expr in (*root.bases, *(kw.value for kw in root.keywords)):
                self._bind_expr_targets(scope, expr)
            for stmt in root.body:
                self._bind_statement(scope, stmt, descend=True)
        elif isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _bind_args(scope, root.args)
            for stmt in root.body:
                self._bind_statement(scope, stmt, descend=True)
            # Decorators, default values, and annotations are evaluated in the enclosing scope.
        for child in _non_body_children(root):
            self._bind_expr_targets(scope, child)

    def _bind_statement(self, scope: Scope, stmt: ast.stmt, *, descend: bool) -> None:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                scope.bindings[local] = Binding(local, "import", module=alias.name, node=stmt)
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name == "*":
                    scope.has_star_import = True
                    continue
                local = alias.asname or alias.name
                scope.bindings[local] = Binding(
                    local,
                    "from-import",
                    module=stmt.module,
                    attr=alias.name,
                    level=stmt.level,
                    node=stmt,
                )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if descend or scope.root is not stmt:
                scope.bindings[stmt.name] = Binding(stmt.name, "local", node=stmt)
            if not descend:
                return
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                self._bind_expr_targets(scope, target)
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor)):
            self._bind_expr_targets(scope, stmt.target)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    self._bind_expr_targets(scope, item.optional_vars)
        elif isinstance(stmt, ast.Try) and hasattr(stmt, "handlers"):
            for handler in stmt.handlers:
                if handler.name:
                    scope.bindings[handler.name] = Binding(handler.name, "local", node=stmt)
        elif isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    scope.bindings[target.id] = Binding(target.id, "unknown", node=stmt)
        elif isinstance(stmt, (ast.Global, ast.Nonlocal)):
            for name in stmt.names:
                scope.bindings[name] = Binding(name, "nonlocal", node=stmt)
        elif stmt.__class__.__name__ in ("Match",):
            for case in getattr(stmt, "cases", ()):
                pattern = getattr(case, "pattern", None)
                if pattern is not None:
                    self._bind_match_pattern(scope, pattern)
        elif stmt.__class__.__name__ == "TypeAlias":
            # ``type X = ...`` (3.12+) binds ``X`` and its type parameters in this scope.
            target = getattr(stmt, "name", None)
            if isinstance(target, ast.Name):
                scope.bindings[target.id] = Binding(target.id, "local", node=stmt)

    def _bind_match_pattern(self, scope: Scope, pattern: ast.AST) -> None:
        """Bind capture names introduced by ``match`` patterns (``case [x, *rest]``)."""
        name = getattr(pattern, "name", None)
        if isinstance(name, str):
            scope.bindings[name] = Binding(name, "local")
        rest = getattr(pattern, "rest", None)
        if isinstance(rest, str):
            scope.bindings[rest] = Binding(rest, "local")
        for child in ast.iter_child_nodes(pattern):
            self._bind_match_pattern(scope, child)

    def _bind_expr_targets(self, scope: Scope, expr: ast.AST) -> None:
        """Bind names assigned anywhere within ``expr`` *without* entering nested scopes."""
        stack = [expr]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                if node.id not in scope.bindings:
                    scope.bindings[node.id] = Binding(node.id, "local")
            elif isinstance(node, ast.Lambda):
                _bind_args(scope, node.args)
                # Defaults are evaluated here; the body is a different scope.
                stack.extend(node.args.defaults)
                stack.extend(d for d in node.args.kw_defaults if d is not None)
                continue
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name not in scope.bindings:
                    scope.bindings[node.name] = Binding(node.name, "local", node=node)
                stack.extend(_non_body_children(node))
                continue
            stack.extend(ast.iter_child_nodes(node))

    # -- resolution ----------------------------------------------------------------------
    def lookup(self, node: ast.AST, name: str) -> Binding | None:
        """Nearest binding for ``name`` visible from ``node`` (``None`` when unbound / shadowed)."""
        scope = self.scope_for(node)
        key = (id(scope.root), name)
        cached = self._resolution_cache.get(key, _MISSING)
        if cached is _MISSING:
            result: Binding | None = None
            for sc in self.chain_for(node):
                binding = sc.bindings.get(name)
                if binding is not None:
                    if binding.kind == "nonlocal":
                        continue
                    result = binding
                    break
                if sc.has_star_import:
                    result = Binding(name, "unknown")
                    break
            self._resolution_cache[key] = result
            cached = result
        else:
            cached = cached  # type: ignore[assignment]
        if cached is not None and _comprehension_shadows(self.tree, node, name):
            return None
        return cached  # type: ignore[return-value]

    def resolve(self, node: ast.AST) -> Resolution | None:
        """Fully-qualified path of a ``Name`` / ``Attribute`` chain, or ``None`` if unprovable."""
        dotted = dotted_name(node)
        if dotted is None:
            return None
        root = attribute_chain_base(node)
        binding = self.lookup(node, root.id)  # type: ignore[attr-defined]
        if binding is None:
            return None
        tail = tuple(dotted.split(".")[1:])
        if binding.kind == "import":
            assert binding.module is not None
            return Resolution(".".join([binding.module, *tail]), binding, root.id, tail)  # type: ignore[arg-type]
        if binding.kind == "from-import":
            module = self.absolute_module(binding)
            if module is None:
                return None
            path = ".".join([module, binding.attr or "", *tail])
            return Resolution(path, binding, root.id, tail)
        return None

    def absolute_module(self, binding: Binding) -> str | None:
        """Resolve a ``from`` import's module, resolving relative levels against ``module_name``."""
        if binding.level == 0:
            return binding.module
        if self.module_name is None:
            return None
        parts = self.module_name.split(".")
        if not self.is_package:
            parts = parts[:-1]
        if binding.level > len(parts):
            return None
        base = parts[: len(parts) - (binding.level - 1)] if binding.level > 1 else parts
        if binding.module:
            return ".".join([*base, binding.module])
        return ".".join(base) if base else None

    def imported_refs(self, binding: Binding) -> list[_ImportedRef]:
        """Alias entries that create ``binding`` (used to remove or rename an import cleanly)."""
        node = binding.node
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            return []
        out: list[_ImportedRef] = []
        for index, alias in enumerate(node.names):
            local = alias.asname or (
                alias.name.split(".", 1)[0] if isinstance(node, ast.Import) else alias.name
            )
            if local == binding.name:
                out.append(_ImportedRef(node, index, alias))
        return out

    # -- context helpers -----------------------------------------------------------------
    def in_type_checking_block(self, node: ast.AST) -> bool:
        """True inside ``if TYPE_CHECKING:`` (annotations there are never evaluated at runtime)."""
        for anc in self.tree.ancestors(node):
            if isinstance(anc, ast.If) and _is_type_checking_test(self, anc.test):
                return True
        return False

    def is_imported_from(
        self, node: ast.AST, modules: tuple[str, ...], names: tuple[str, ...] | None = None
    ) -> bool:
        """True when ``node`` is a ``Name`` imported from one of ``modules`` (optionally one of ``names``)."""
        if not isinstance(node, ast.Name):
            return False
        binding = self.lookup(node, node.id)
        if binding is None or binding.kind != "from-import":
            return False
        module = self.absolute_module(binding)
        if module is None or module not in modules:
            return False
        return names is None or (binding.attr or "") in names


_MISSING = object()


def _bind_args(scope: Scope, args: ast.arguments) -> None:
    all_args = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    if args.vararg:
        all_args.append(args.vararg)
    if args.kwarg:
        all_args.append(args.kwarg)
    for a in all_args:
        scope.bindings[a.arg] = Binding(a.arg, "local")


def _enclosing_scope_root(tree: Tree, node: ast.AST) -> ast.AST:
    for anc in tree.ancestors(node):
        if isinstance(anc, _SCOPE_NODES):
            return anc
    return tree.tree


def _non_body_children(node: ast.AST) -> list[ast.AST]:
    """Children of a nested scope node that are evaluated in the *enclosing* scope."""
    out: list[ast.AST] = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        out.extend(node.decorator_list)
        out.extend(node.args.defaults)
        out.extend(d for d in node.args.kw_defaults if d is not None)
        out.extend(tp for tp in getattr(node, "type_params", ()) or ())
    elif isinstance(node, ast.ClassDef):
        out.extend(node.decorator_list)
        out.extend(node.bases)
        out.extend(kw.value for kw in node.keywords)
        out.extend(tp for tp in getattr(node, "type_params", ()) or ())
    return out


def _comprehension_shadows(tree: Tree, node: ast.AST, name: str) -> bool:
    """True when ``name`` is a comprehension target enclosing ``node`` (e.g. ``[json for json in xs]``)."""
    for anc in tree.ancestors(node):
        if isinstance(anc, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for gen in anc.generators:
                targets: list[ast.AST] = [gen.target]
                while targets:
                    t = targets.pop()
                    if isinstance(t, ast.Name) and t.id == name:
                        return True
                    targets.extend(ast.iter_child_nodes(t))
        elif isinstance(anc, _SCOPE_NODES):
            return False
    return False


def _is_type_checking_test(resolver: Resolver, test: ast.AST) -> bool:
    if isinstance(test, ast.Name):
        return resolver.is_imported_from(test, tuple(_TYPE_CHECKING_MODULES), ("TYPE_CHECKING",))
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        base = attribute_chain_base(test)
        if isinstance(base, ast.Name):
            binding = resolver.lookup(test, base.id)
            return (
                binding is not None
                and binding.kind == "import"
                and binding.module in _TYPE_CHECKING_MODULES
            )
    return False


def iter_bindings(scope: Scope) -> Iterator[Binding]:
    yield from scope.bindings.values()
