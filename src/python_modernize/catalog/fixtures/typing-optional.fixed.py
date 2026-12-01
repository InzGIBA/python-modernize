from typing import Optional, Union

def find(name: str) -> str | None:
    return name or None

def pair(a: int | None, b: "Optional[bytes]") -> list[int] | None:
    return a, b

OptionalAlias = Optional
x: OptionalAlias[int] = None
