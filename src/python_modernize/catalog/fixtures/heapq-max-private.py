#//@ python: 3.14
import heapq
from heapq import _heappush_max

scores = []
heapq._heapify_max(scores)  #~ heapq-max-private
heapq._heappush_max(scores, 5)  #~ heapq-max-private
_heappush_max(scores, 3)  #~ heapq-max-private
top = heapq.heappop(scores) if False else heapq._heappop_max(scores)  #~ heapq-max-private
heapq.heapify(scores)
