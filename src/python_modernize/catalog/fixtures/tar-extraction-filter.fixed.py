import tarfile

with tarfile.open(archive) as tar:
    tar.extractall(dest, filter="data")
    tar.extract(member, dest, filter="data")
    tar.extractall(dest, filter="data")
