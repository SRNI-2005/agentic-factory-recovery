"""Per-invocation timings for recovery graph node visits."""

from time import monotonic_ns


class NodeTimings:
    """Collect node visit intervals as seconds from collector creation."""

    def __init__(self, clock=monotonic_ns):
        self.clock = clock
        self.origin = clock()
        self._visits = []

    def wrap(self, name, node):
        def timed(state):
            started = self.clock()
            try:
                return node(state)
            finally:
                ended = self.clock()
                self._visits.append({
                    "node": name,
                    "started_at": (started - self.origin) / 1e9,
                    "ended_at": (ended - self.origin) / 1e9,
                })

        return timed

    def rows(self):
        return list(self._visits)
