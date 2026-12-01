#//@ python: 3.12
import asyncio
import pkgutil
import ssl
from unittest import TestCase

@asyncio.coroutine  #~ py312-removed-api
def legacy(): ...
loader = pkgutil.ImpImporter  #~ py312-removed-api
wrapped = ssl.wrap_socket(sock)  #~ py312-removed-api
ok = pkgutil.get_data
