#//@ python: 3.11
#//@ deps: toml
import toml

text = toml.loads("[a]")  #~ toml-to-tomllib
with open("p", "rb") as fh:
    toml.load(fh)  #~ toml-to-tomllib
toml.dumps({"a": 1})
