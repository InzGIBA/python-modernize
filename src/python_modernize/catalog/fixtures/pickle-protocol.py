#//@ python: 3.11
import pickle

data = pickle.dumps({"a": 1}, protocol=4)  #~ pickle-protocol
with open("x", "wb") as fh:
    pickle.dump(data, fh, protocol=2)  #~ pickle-protocol
newest = pickle.dumps(data, protocol=5)
