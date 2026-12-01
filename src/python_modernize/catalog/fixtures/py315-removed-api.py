#//@ python: 3.15
import glob
import platform
from pathlib import PurePath

files = glob.glob1(directory, "*.txt")  #~ py315-removed-api
java = platform.java_ver()  #~ py315-removed-api
reserved = PurePath.is_reserved  #~ py315-removed-api
ok = glob.glob("*.txt")
