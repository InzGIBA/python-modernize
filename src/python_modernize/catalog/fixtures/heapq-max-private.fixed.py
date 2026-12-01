import heapq
from heapq import heappush_max

scores = []
heapq.heapify_max(scores)
heapq.heappush_max(scores, 5)
heappush_max(scores, 3)
top = heapq.heappop(scores) if False else heapq.heappop_max(scores)
heapq.heapify(scores)
