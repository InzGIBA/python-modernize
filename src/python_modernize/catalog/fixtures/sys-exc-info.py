#//@ python: 3.11
import sys

def handle():
    err = sys.exc_info()[1]  #~ sys-exc-info
    kind, value, tb = sys.exc_info()
    return err
