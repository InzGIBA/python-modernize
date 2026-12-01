#//@ python: 3.11
defaults = {"a": 1}
overrides = {"b": 2}
merged = {**defaults, **overrides}  #~ dict-merge
mixed = {**defaults, "c": 3}
literal = {"x": 1}
one = {**defaults}
