#//@ python: 3.14
def send():
    try:
        return deliver()
    finally:
        return None  #~ pep765-finally-control-flow

def iterate(items):
    for item in items:
        try:
            process(item)
        finally:
            continue  #~ pep765-finally-control-flow

def nested_finally(items):
    try:
        pass
    finally:
        for item in items:
            break
