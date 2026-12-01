#//@ python: 3.11
import math
from math import gcd, lcm

g = math.gcd(math.gcd(12, 18), 24)  #~ math-gcd-lcm-variadic
l = lcm(lcm(4, 6), 8)  #~ math-gcd-lcm-variadic
plain = math.gcd(12, 18)
