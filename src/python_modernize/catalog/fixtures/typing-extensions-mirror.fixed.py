from typing import Self, override
from typing import TypeIs
from typing_extensions import NotAPythonName

class Node:
    def parent(self) -> Self: ...

    @override
    def __repr__(self) -> str: ...
