#//@ python: 3.13
import locale
import unittest
import re

locale.resetlocale()  #~ py313-removed-api
suite = unittest.makeSuite(MyTest)  #~ py313-removed-api
rx = re.compile("x")
