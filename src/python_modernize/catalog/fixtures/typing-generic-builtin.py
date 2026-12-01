#//@ python: 3.11
from typing import Dict, List, Mapping, Text
from collections.abc import Sequence

def top(items: List[int], weights: Mapping[str, float]) -> Dict[str, List[int]]:  #~ typing-generic-builtin #~ typing-generic-builtin #~ typing-generic-builtin #~ typing-generic-builtin
    return {}

def render(body: Text) -> Text:
    return body

def keep(seq: Sequence[str]) -> list[int]:
    return [len(s) for s in seq]
