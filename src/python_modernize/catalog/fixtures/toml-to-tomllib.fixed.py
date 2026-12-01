import toml
import tomllib

text = tomllib.loads("[a]")
with open("p", "rb") as fh:
    toml.load(fh)
toml.dumps({"a": 1})
