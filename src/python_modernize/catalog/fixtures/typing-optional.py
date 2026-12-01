#//@ python: 3.11
from typing import Optional, Union

def find(name: str) -> Optional[str]:  #~ typing-optional
    return name or None

def pair(a: Optional[int], b: "Optional[bytes]") -> Optional[list[int]]:  #~ typing-optional #~ typing-optional
    return a, b

OptionalAlias = Optional
x: OptionalAlias[int] = None
