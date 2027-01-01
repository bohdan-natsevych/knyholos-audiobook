"""What happened in the app, in order, for the log of the page."""
import collections
import threading
import time

KEPT = 5000     # entries


class Activity:
    def __init__(self):
        self._lock = threading.Lock()
        self._entries = collections.deque(maxlen=KEPT)
        self._last = 0

    def add(self, who: str, text: str) -> None:
        with self._lock:
            self._last += 1
            self._entries.append({"n": self._last, "time": time.strftime("%H:%M:%S"), "who": who, "text": text})

    def since(self, n: int) -> dict:
        """{"last": the number of the newest entry, "entries": those after the number `n`}. An `n` above the last one
        is of the app before it was started again, so all entries are new."""
        with self._lock:
            if n > self._last:
                n = 0
            return {"last": self._last, "entries": [entry for entry in self._entries if entry["n"] > n]}
