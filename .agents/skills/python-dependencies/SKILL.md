---
name: python-dependencies
description: Resolution. Use before adding or upgrading a dependency, changing the supported Python floor, or writing a parser/serializer instead of a library.
---

# Dependency resolution

- The runtime package has **zero** dependencies; keep it that way — stdlib `ast`, `tokenize`, `tomllib`, `re`, and `hashlib` cover every need.
- Development dependencies live in `[dependency-groups] dev` (`pytest`, `ruff`) and `xtask` (workspace member); never add them to `[project] dependencies`.
- Raise `requires-python` only together with classifiers, CI matrices, README, and `guidelines` floor defaults.
- Prefer catalog data over new libraries; never add a TOML writer, AST formatter, or diff library.
