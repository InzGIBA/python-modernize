mask = 0b1011
popcount = mask.bit_count()
wide = (mask & 0xFF).bit_count()
as_string = bin(mask).count("0")
