#//@ python: 3.13
from typing_extensions import Self, override  #~ typing-extensions-mirror
from typing_extensions import TypeIs  #~ typing-extensions-mirror
from typing_extensions import NotAPythonName

class Node:
    def parent(self) -> Self: ...

    @override
    def __repr__(self) -> str: ...
