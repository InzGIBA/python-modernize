#//@ python: 3.11
import functools
from functools import lru_cache

@functools.lru_cache(maxsize=None)  #~ functools-cache
def fib(n: int) -> int:
    return n if n < 2 else fib(n - 1) + fib(n - 2)

@lru_cache(maxsize=None)  #~ functools-cache
def small(n: int) -> int:
    return n * 2

@functools.lru_cache(maxsize=128)
def bounded(n: int) -> int:
    return n

@functools.lru_cache(maxsize=None, typed=True)
def typed(n) -> int:
    return int(n)

def shadowed(functools):
    @functools.lru_cache(maxsize=None)
    def inner(n):
        return n
    return inner
