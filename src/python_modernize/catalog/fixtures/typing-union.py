#//@ python: 3.11
import typing
from typing import Union, Optional

def parse(raw: Union[str, bytes, None]) -> Union[int, float]:  #~ typing-union #~ typing-union
    return raw

def nested(a: Union[Union[int, str], float]):  #~ typing-union
    return a

def qualified(a: typing.Union[int, str]):  #~ typing-union
    return a

UnionAlias = Union
def via_alias(a: UnionAlias[int, str]):
    return a
