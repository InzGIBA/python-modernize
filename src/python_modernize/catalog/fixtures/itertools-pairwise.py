#//@ python: 3.11
points = [(0, 0), (1, 1), (2, 2)]
for prev, cur in zip(points, points[1:]):  #~ itertools-pairwise
    print(prev, cur)
pairs = list(zip(points, points[1:]))  #~ itertools-pairwise
zipped = zip(points, points[0:])
