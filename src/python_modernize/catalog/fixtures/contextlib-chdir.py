#//@ python: 3.11
import os

old = os.getcwd()
try:
    os.chdir(build_dir)  #~ contextlib-chdir
    run_build()
finally:
    os.chdir(old)
