import tomllib
from tomllib import loads, TOMLDecodeError

text = tomllib.loads("[a]")
try:
    loads("[b]")
except TOMLDecodeError:
    pass
