import functools
from functools import partial

class Handler:
    on_event = staticmethod(functools.partial(handle, "event"))
    on_other = staticmethod(partial(handle, "other"))
    wrapped = staticmethod(partial(handle, "x"))

def outside():
    return functools.partial(handle, "y")
