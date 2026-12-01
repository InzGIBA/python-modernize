import sys

def handle():
    err = sys.exception()
    kind, value, tb = sys.exc_info()
    return err
