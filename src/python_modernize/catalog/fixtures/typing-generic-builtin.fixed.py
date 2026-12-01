from typing import Text
from collections.abc import Sequence
import collections.abc

def top(items: list[int], weights: collections.abc.Mapping[str, float]) -> dict[str, list[int]]:
    return {}

def render(body: Text) -> Text:
    return body

def keep(seq: Sequence[str]) -> list[int]:
    return [len(s) for s in seq]
