path = "/api/users"
name = "/api/users"
suffix = "report.txt"

clean = path.removeprefix("/api/")
stem = suffix.removesuffix(".txt")
other = path[: -len("/api/")] if path.startswith("/api/") else path
