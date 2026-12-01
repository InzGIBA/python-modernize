#//@ python: 3.11
try:
    p.relative_to(root)  #~ pathlib-is-relative-to
    inside = True
except ValueError:
    inside = False

try:
    rel = p.relative_to(root)
except ValueError:
    rel = None
