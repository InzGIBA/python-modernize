#//@ python: 3.14
import ast
import pkgutil
import sqlite3

for node in ast.walk(tree):
    if isinstance(node, ast.Str):  #~ py314-removed-api
        print(node.s)
loader = pkgutil.get_loader("pkg")  #~ py314-removed-api
version = sqlite3.version  #~ py314-removed-api
constant = ast.Constant
