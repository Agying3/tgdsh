"""Bounded asynchronous snapshots for expensive operator read models."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import threading
import time


# Do not queue unbounded rebuilds behind a slow database read. Requests that cannot
# acquire a slot receive a short retry hint and remain non-blocking.
_MAX_REFRESHES = 2
_REFRESHERS = ThreadPoolExecutor(max_workers=_MAX_REFRESHES, thread_name_prefix="operator-snapshot")
_REFRESH_SLOTS = threading.BoundedSemaphore(_MAX_REFRESHES)


class SnapshotCache:
    """Serve complete snapshots immediately and rebuild changed/missing ones off-thread.

    Cold and stale requests never run the expensive factory in the HTTP request thread.
    The cache is bounded, per-key rebuilds are single-flight, and invalidation prevents
    an older in-flight result from being published after a newer write.
    """
    def __init__(self, capacity=12, retry_base=5.0, retry_max=60.0):
        if capacity < 1 or retry_base <= 0 or retry_max < retry_base:
            raise ValueError("invalid snapshot cache limits")
        self.capacity = capacity
        self.retry_base = retry_base
        self.retry_max = retry_max
        self._condition = threading.Condition()
        self._values = OrderedDict()
        self._active = {}       # key -> (revision, generation)
        self._requested = {}    # latest revision requested while a rebuild is active
        self._failures = {}     # key -> (revision, failed_at, attempts)
        self._generation = {}

    def get(self, key, revision, factory):
        with self._condition:
            entry = self._values.get(key)
            if entry and entry[0] == revision:
                self._values.move_to_end(key)
                return self._response(key, entry, revision)

            self._request_refresh_locked(key, revision, factory)
            if entry:
                self._values.move_to_end(key)
                return self._response(key, entry, revision)
            return self._pending_response(key, revision)

    def _request_refresh_locked(self, key, revision, factory):
        generation = self._generation.get(key, 0)
        active = self._active.get(key)
        if active:
            if active != (revision, generation):
                self._requested[key] = (revision, factory, generation)
            else:
                # A previously queued revision is obsolete if callers have returned
                # to the revision the active refresh is already building.
                self._requested.pop(key, None)
            return

        failure = self._failures.get(key)
        if failure and failure[0] == revision and self._retry_remaining(failure) > 0:
            return
        self._start_locked(key, revision, factory, generation)

    def _start_locked(self, key, revision, factory, generation):
        if not _REFRESH_SLOTS.acquire(blocking=False):
            return False
        self._active[key] = (revision, generation)
        try:
            _REFRESHERS.submit(self._refresh, key, revision, factory, generation)
        except BaseException:
            self._active.pop(key, None)
            _REFRESH_SLOTS.release()
            raise
        return True

    def _refresh(self, key, revision, factory, generation):
        try:
            value = factory()
            if not isinstance(value, dict):
                raise TypeError("snapshot factory must return a dictionary")
            entry = (revision, value, time.time())
            error = None
        except BaseException as exc:
            entry = None
            error = exc

        with self._condition:
            if self._generation.get(key, 0) == generation:
                if entry is not None:
                    self._store(key, entry)
                    self._failures.pop(key, None)
                elif isinstance(error, Exception):
                    prior = self._failures.get(key)
                    attempts = prior[2] + 1 if prior and prior[0] == revision else 1
                    self._failures[key] = (revision, time.monotonic(), attempts)

            self._active.pop(key, None)
            _REFRESH_SLOTS.release()
            requested = self._requested.pop(key, None)
            if requested and requested[2] == self._generation.get(key, 0):
                next_revision, next_factory, next_generation = requested
                current = self._values.get(key)
                if not current or current[0] != next_revision:
                    self._request_refresh_locked(key, next_revision, next_factory)
            self._condition.notify_all()

    def _retry_remaining(self, failure):
        delay = min(self.retry_max, self.retry_base * (2 ** min(failure[2] - 1, 10)))
        return max(0.0, delay - (time.monotonic() - failure[1]))

    def _metadata(self, key, revision, *, ready, stale):
        generation = self._generation.get(key, 0)
        active = self._active.get(key)
        requested = self._requested.get(key)
        refreshing = bool(active == (revision, generation) or
                          (requested and requested[0] == revision and requested[2] == generation))
        failure = self._failures.get(key)
        failed = bool(failure and failure[0] == revision and not refreshing)
        retry_after = 0
        if refreshing:
            retry_after = 1000
        elif failed:
            retry_after = max(1000, int(self._retry_remaining(failure) * 1000))
        elif not ready or stale:
            retry_after = 1000
        return {"ready": ready, "stale": stale, "refreshing": refreshing,
                "refreshFailed": failed, "retryAfterMs": retry_after}

    def _response(self, key, entry, revision):
        result = dict(entry[1])
        stale = entry[0] != revision
        metadata = self._metadata(key, revision, ready=True, stale=stale)
        metadata["updatedAt"] = entry[2]
        result["_cache"] = metadata
        return result

    def _pending_response(self, key, revision):
        return {"_cache": self._metadata(key, revision, ready=False, stale=False)}

    def _store(self, key, entry):
        self._values[key] = entry
        self._values.move_to_end(key)
        while len(self._values) > self.capacity:
            old_key, _ = self._values.popitem(last=False)
            self._failures.pop(old_key, None)
            self._requested.pop(old_key, None)

    def invalidate(self, key=None):
        """Invalidate snapshots and fence off older in-flight results."""
        with self._condition:
            keys = set(self._values) | set(self._active) | set(self._requested) | set(self._failures)
            if key is not None:
                keys = {key}
            for item in keys:
                self._generation[item] = self._generation.get(item, 0) + 1
                self._values.pop(item, None)
                self._requested.pop(item, None)
                self._failures.pop(item, None)
            self._condition.notify_all()
