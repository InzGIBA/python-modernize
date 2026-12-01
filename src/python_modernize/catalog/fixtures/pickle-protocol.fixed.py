import pickle

data = pickle.dumps({"a": 1})
with open("x", "wb") as fh:
    pickle.dump(data, fh)
newest = pickle.dumps(data, protocol=5)
