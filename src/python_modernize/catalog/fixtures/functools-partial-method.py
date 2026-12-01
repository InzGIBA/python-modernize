#//@ python: 3.14
import functools
from functools import partial

class Handler:
    on_event = functools.partial(handle, "event")  #~ functools-partial-method
    on_other = partial(handle, "other")  #~ functools-partial-method
    wrapped = staticmethod(partial(handle, "x"))

def outside():
    return functools.partial(handle, "y")
