from typing import Union, Optional

def parse(raw: str | bytes | None) -> int | float:
    return raw

def nested(a: int | str | float):
    return a

def qualified(a: int | str):
    return a

UnionAlias = Union
def via_alias(a: UnionAlias[int, str]):
    return a
