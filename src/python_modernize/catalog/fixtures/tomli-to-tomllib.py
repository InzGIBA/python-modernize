#//@ python: 3.11
#//@ deps: tomli
import tomli  #~ tomli-to-tomllib
from tomli import loads, TOMLDecodeError  #~ tomli-to-tomllib

text = tomli.loads("[a]")
try:
    loads("[b]")
except TOMLDecodeError:
    pass
