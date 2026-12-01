#//@ python: 3.11
import functools
import operator
from functools import reduce
from operator import mul

total = functools.reduce(operator.mul, [1, 2, 3], 1)  #~ math-prod
short = reduce(mul, (2, 3))  #~ math-prod
lam = functools.reduce(lambda a, b: a * b, [4, 5])  #~ math-prod
other = functools.reduce(operator.add, [1, 2], 1)
