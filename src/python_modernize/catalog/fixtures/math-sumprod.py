#//@ python: 3.12
xs = [1.0, 2.0]
ys = [3.0, 4.0]
dot = sum(x * y for x, y in zip(xs, ys))  #~ math-sumprod
reversed_order = sum(y * x for x, y in zip(xs, ys))  #~ math-sumprod
plain = sum(x * 2 for x in xs)
