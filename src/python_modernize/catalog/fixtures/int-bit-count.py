#//@ python: 3.11
mask = 0b1011
popcount = bin(mask).count("1")  #~ int-bit-count
wide = bin(mask & 0xFF).count("1")  #~ int-bit-count
as_string = bin(mask).count("0")
