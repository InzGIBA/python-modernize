---
name: python-idiomatic
description: Contracts. Use when designing a Python type, signature, protocol, conversion, or resolving ownership and equality.
---

# Idiomatic contracts

- Make admissible states explicit: `@dataclass(frozen=True, slots=True)` for value objects, `TypedDict` / `NamedTuple` for shapes, `Literal` for closed sets, `Final` for constants.
- Prefer `collections.abc` protocols (`Iterable`, `Mapping`, `Callable`) for parameters and concrete builtin generics (`list[int]`, `dict[str, int]`) for returns; use PEP 695 syntax on 3.12+.
- Use `Self` for `self` return types, `TypeIs` for narrowing guards, `ParamSpec` / `Concatenate` for decorators, `assert_never` for exhaustiveness.
- Keep independently varying facts independent; wrap distinct units in `NewType`.
- Validate at the owning boundary (`__post_init__`, `__init__`), not at every use site.
- Implement `__eq__`/`__hash__` together, `__enter__`/`__exit__` as a pair, `__iter__` with `__next__` only on dedicated iterator classes.
- Use `Enum`/`StrEnum` for enumerations (`StrEnum` on 3.11+ when string semantics matter).
