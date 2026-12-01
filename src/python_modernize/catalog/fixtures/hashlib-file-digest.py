#//@ python: 3.11
import hashlib

h = hashlib.sha256()
for chunk in iter(lambda: fh.read(1 << 20), b""):  #~ hashlib-file-digest
    h.update(chunk)
