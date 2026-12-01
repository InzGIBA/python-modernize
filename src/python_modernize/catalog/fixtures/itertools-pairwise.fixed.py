import itertools

points = [(0, 0), (1, 1), (2, 2)]
for prev, cur in itertools.pairwise(points):
    print(prev, cur)
pairs = list(itertools.pairwise(points))
zipped = zip(points, points[0:])
