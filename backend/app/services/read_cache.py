"""Short-lived, bounded snapshots of successful upstream reads."""

from collections import OrderedDict
from concurrent.futures import Future
from threading import Lock
from time import monotonic


class ReadCache:
    def __init__(self, *, ttl: float, max_entries: int):
        self.ttl = ttl
        self.max_entries = max_entries
        self._entries = OrderedDict()
        self._loading = {}
        self._lock = Lock()

    def read(self, key, load, *, refresh=False):
        with self._lock:
            cached = self._entries.get(key)
            if not refresh and cached and cached[0] > monotonic():
                self._entries.move_to_end(key)
                return cached[1]
            existing = key in self._loading
            future = self._loading.setdefault(key, Future())
        if existing:
            return future.result()
        try:
            value = load()
            with self._lock:
                self._entries[key] = (monotonic() + self.ttl, value)
                self._entries.move_to_end(key)
                if len(self._entries) > self.max_entries:
                    self._entries.popitem(last=False)
            future.set_result(value)
            return value
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                del self._loading[key]
