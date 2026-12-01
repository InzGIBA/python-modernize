import functools
import operator
from operator import mul
import math

total = math.prod([1, 2, 3])
short = math.prod((2, 3))
lam = math.prod([4, 5])
other = functools.reduce(operator.add, [1, 2], 1)
