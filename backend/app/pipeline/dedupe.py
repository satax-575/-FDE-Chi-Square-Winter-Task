import asyncio
from contextlib import asynccontextmanager
import hashlib
import re

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(text: str) -> str:
    """Drop lone surrogates and NUL/control chars before hashing or Postgres persistence."""
    clean = text.encode("utf-8", "ignore").decode("utf-8")
    return _CONTROL_CHARS_RE.sub("", clean)


def compute_dedupe_hash(source: str, cleaned_text: str) -> str:
    normalized = " ".join(cleaned_text.strip().lower().split())
    return hashlib.sha256(f"{source}:{normalized}".encode("utf-8")).hexdigest()


class PerHashLockManager:
    """Ref-counted per-hash asyncio.Lock manager that cleans up idle locks."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._refcounts: dict[str, int] = {}

    @asynccontextmanager
    async def acquire(self, key: str):
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
            self._refcounts[key] = 0
        self._refcounts[key] += 1
        try:
            async with lock:
                yield
        finally:
            self._refcounts[key] -= 1
            if self._refcounts[key] <= 0:
                self._refcounts.pop(key, None)
                self._locks.pop(key, None)


dedupe_lock_manager = PerHashLockManager()
