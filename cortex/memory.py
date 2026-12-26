"""Per-launch admission and retained bytes. Only OS containment is a hard limit."""
from __future__ import annotations

import os
import sys
import threading
from collections import OrderedDict, deque
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from . import config


def _group():
    if sys.platform == "linux":
        try:
            for line in Path("/proc/self/cgroup").read_text().splitlines():
                if line.startswith("0::/") and ".." not in Path(line[3:]).parts:
                    return Path("/sys/fs/cgroup") / line[4:]
        except OSError:
            pass
    return None


def _charge(name):
    try:
        return int((_GROUP / name).read_text()) if _GROUP else None
    except (OSError, ValueError):
        return None


_GROUP = _group()
_MAX = _charge("memory.max")
CONTAINED = bool(_MAX and _MAX <= config.MEMORY_BYTES and _charge("memory.swap.max") == 0
                 and _charge("memory.current") is not None)
if config.REQUIRE_CONTAINMENT and not CONTAINED:
    raise ValueError("CORTEX_REQUIRE_CONTAINMENT needs cgroup v2 memory.max at or below "
                     "CORTEX_MEMORY_BYTES and memory.swap.max=0")
_LIMIT = min(config.MEMORY_BYTES, _MAX or config.MEMORY_BYTES)
_WORK = _LIMIT * 4 // 5
WORKERS = min(4, max(1, _LIMIT // 256_000_000))


class ResourceLimit(Exception):
    """Never attach user text, request arguments or filesystem paths."""

    def __init__(self, scope, limit=None, *, retryable=False):
        super().__init__("resource_limit")
        self.scope = scope
        self.limit = _LIMIT if limit is None else limit
        self.retryable = retryable

    def to_dict(self):
        return dict(error="resource_limit", scope=self.scope, limit_bytes=self.limit,
                    retryable=self.retryable, complete=False,
                    action=("Retry after other work finishes." if self.retryable else
                            "Use a smaller source, narrower folder, or fewer results."))


def usage():
    # Only charge the whole group if it really bounds this launch. An unrelated
    # login session's page cache is not this process's footprint.
    if _MAX and _MAX <= config.MEMORY_BYTES:
        used = _charge("memory.current")
        if used is not None:
            return used
    if sys.platform == "linux":
        try:
            return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            pass
    if sys.platform == "darwin":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Keep a runtime allowance even without a portable resident measurement.
    return max(96_000_000, _LIMIT // 4)


# A single LRU across scopes. Owners are opaque tokens, never path decisions.
_cache = OrderedDict()
_retained = 0
_lock = threading.RLock()


def cache_info():
    with _lock:
        return {"entries": len(_cache), "bytes": _retained, "limit": config.CACHE_BYTES}


def clear_caches(owner=None):
    global _retained
    with _lock:
        if owner is None:
            _cache.clear()
            _retained = 0
        else:
            for key in [k for k in _cache if k[0] is owner]:
                _retained -= _cache.pop(key)[0]


def lookup(owner, key):
    with _lock:
        token = owner, key
        if token in _cache:
            _cache.move_to_end(token)
            return _cache[token][1]
        return None


def cached(owner, key, charge, create, count=16):
    """Admit before building. Never hold this lock over provider I/O."""
    global _retained
    if charge > config.CACHE_BYTES:
        return create()
    token = owner, key
    with _lock:
        if token in _cache:
            _cache.move_to_end(token)
            return _cache[token][1]
        owned = [k for k in _cache if k[0] is owner]
        if len(owned) >= count:
            _retained -= _cache.pop(owned[0])[0]
        while _retained + charge > config.CACHE_BYTES or len(_cache) >= 256:
            _retained -= _cache.popitem(last=False)[1][0]
        value = create()
        if usage() < _WORK - config.CACHE_BYTES:
            _cache[token] = charge, value
            _retained += charge
        return value


def check(scope, size, limit):
    if size > limit:
        clear_caches()
        raise ResourceLimit(scope, limit)


def source_limit():
    return min(32_000_000, _LIMIT // 64)


def admit(scope, estimate=0):
    """Check peak working estimates before expansion and evict on pressure."""
    check(scope, estimate, _WORK // 2)
    if getattr(_local, "inside", False):
        # Keep each concurrent request's largest estimate until it unwinds.
        ident = threading.get_ident()
        with _condition:
            estimated = sum(_reserved.values()) - _reserved.get(ident, 0) + estimate
            if estimated > _WORK * 3 // 4:
                raise ResourceLimit(scope, retryable=True)
            _reserved[ident] = max(estimate, _reserved.get(ident, 0))
    if usage() + estimate >= _WORK:
        clear_caches()
        if usage() + estimate >= _WORK:
            raise ResourceLimit(scope, retryable=True)


def read_bytes(path):
    limit = source_limit()
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        check("source", size, limit)
        if size > 65536:
            admit("source", size * 12)
        data = stream.read(size + 1)
        if len(data) != size:
            raise OSError("source changed during read")
        return data


def read_text(path, errors="replace"):
    return read_bytes(path).decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")


def line_count(text):
    # Bound splitlines() without first constructing the list. Count CRLF conservatively.
    return 1 + sum(text.count(c) for c in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")


def lines(text, *, keepends=True):
    cost = 12*len(text) + 160*line_count(text)
    if cost > 65536:
        admit("lines", cost)
    return text.splitlines(keepends=keepends)


def batch_size():
    # A float plus its list slot, response JSON and validation copies.
    room = _WORK - usage()
    if room < _LIMIT // 8:
        clear_caches()
        room = _WORK - usage()
    return max(1, min(config.EMBED_BATCH_SIZE, 64, room // (256 * config.EMBED_DIM)))


_condition = threading.Condition()
_queue = deque()
_active = 0
_reserved = {}
_local = threading.local()


@contextmanager
def operation():
    """FIFO, eight waiting calls at most. Nested calls share the outer slot."""
    global _active
    if getattr(_local, "inside", False):
        yield
        return
    with _condition:
        if len(_queue) >= 8:
            raise ResourceLimit("concurrency", retryable=True)
        ticket = object()
        _queue.append(ticket)
        try:
            def ready():
                slots = 1 if usage() > _LIMIT * 3 // 5 else WORKERS
                return _queue[0] is ticket and _active < slots
            if not _condition.wait_for(ready, timeout=0.5):
                raise ResourceLimit("concurrency", retryable=True)
            _active += 1
        finally:
            _queue.remove(ticket)
            _condition.notify_all()
    _local.inside = True
    try:
        admit("runtime")
        yield
    except MemoryError:
        clear_caches()
        raise ResourceLimit("runtime", retryable=True) from None
    finally:
        _local.inside = False
        with _condition:
            _reserved.pop(threading.get_ident(), None)
            _active -= 1
            _condition.notify_all()


def bounded(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        with operation():
            return fn(*args, **kwargs)
    return call


def counted(items, scope, cost):
    for n, item in enumerate(items, 1):
        check(scope, n*cost, _LIMIT // 8)
        if n % 256 == 0:
            admit(scope, n*cost)
        yield item


def collect(items, scope, cost):
    return list(counted(items, scope, cost))
