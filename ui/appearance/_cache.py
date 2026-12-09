"""Small shared LRU for GUI-thread rasters; bytes estimate excludes Qt overhead."""
from collections import OrderedDict


class RasterCache:
    def __init__(self, limit, budget=4 * 1024 * 1024):
        self.limit = limit
        self.budget = budget
        self._items = OrderedDict()
        self.clear()

    def get(self, key):
        if key not in self._items:
            self.misses += 1
            return None
        self.hits += 1
        self._items.move_to_end(key)
        return self._items[key][0]

    def put(self, key, pixmap):
        size = pixmap.width() * pixmap.height() * 4
        if size > self.budget:
            return
        if key in self._items:
            self.bytes -= self._items.pop(key)[1]
        self._items[key] = (pixmap, size)
        self.bytes += size
        while len(self._items) > self.limit or self.bytes > self.budget:
            self.bytes -= self._items.popitem(last=False)[1][1]

    def clear(self):
        self._items.clear()
        self.bytes = self.hits = self.misses = 0

    def info(self):
        return dict(entries=len(self._items), limit=self.limit, raster_bytes=self.bytes,
                    budget=self.budget, hits=self.hits, misses=self.misses)
