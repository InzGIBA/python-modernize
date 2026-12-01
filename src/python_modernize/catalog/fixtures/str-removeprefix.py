#//@ python: 3.11
path = "/api/users"
name = "/api/users"
suffix = "report.txt"

clean = path[len("/api/"):] if path.startswith("/api/") else path  #~ str-removeprefix
stem = suffix[:len(suffix) - len(".txt")] if suffix.endswith(".txt") else suffix  #~ str-removeprefix
other = path[: -len("/api/")] if path.startswith("/api/") else path
