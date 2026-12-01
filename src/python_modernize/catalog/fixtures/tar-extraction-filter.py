#//@ python: 3.12
import tarfile

with tarfile.open(archive) as tar:
    tar.extractall(dest)  #~ tar-extraction-filter
    tar.extract(member, dest)  #~ tar-extraction-filter
    tar.extractall(dest, filter="data")
