"""Paced, cached Wikidata reads shared across request event loops in one app instance."""

from __future__ import annotations

import json
import math
from asyncio import sleep as async_sleep
from collections import OrderedDict
from copy import deepcopy
from email.utils import parsedate_to_datetime
from threading import Lock
from time import monotonic
from time import time as walltime
from typing import Any

import httpx

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
RETRYABLE_API_ERRORS = {"maxlag", "ratelimited"}


def retry_after_seconds(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = parsedate_to_datetime(value).timestamp() - walltime()
        except (ValueError, TypeError, OverflowError):
            return 0.0
    return max(0.0, delay) if math.isfinite(delay) else 0.0


class WikidataRequestPolicy:
    def __init__(self, interval: float, retries: int, backoff: float, cache_ttl: float, cache_size: int):
        self.interval = interval
        self.retries = retries
        self.backoff = backoff
        self.cache_ttl = cache_ttl
        self.cache_size = cache_size
        # Flask analyses use separate asyncio.run loops, so asyncio locks cannot be shared here.
        self._lock = Lock()
        self._active = False
        self._next_request = 0.0
        self._cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def _cached(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            expires, value = entry
            if expires <= monotonic():
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return deepcopy(value)

    def _store(self, key: str, value: dict[str, Any]) -> None:
        if self.cache_ttl <= 0:
            return
        with self._lock:
            self._cache[key] = (monotonic() + self.cache_ttl, deepcopy(value))
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)

    async def _acquire(self) -> None:
        while True:
            with self._lock:
                delay = self._next_request - monotonic()
                if not self._active and delay <= 0:
                    self._active = True
                    return
                wait = 0.05 if self._active else max(0.001, delay)
            # All waits yield to the analysis deadline and do not block other request threads.
            await async_sleep(min(wait, 60.0))

    def _release(self, sent: bool, cooldown: float) -> None:
        with self._lock:
            if sent:
                self._next_request = max(self._next_request, monotonic() + max(self.interval, cooldown))
            self._active = False

    async def get_json(
        self,
        client: httpx.AsyncClient,
        url: str,
        params: dict[str, Any],
        headers: dict[str, str] | None = None,
        *,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        key = json.dumps([url, params, headers], sort_keys=True, ensure_ascii=False)
        for attempt in range(self.retries + 1):
            cached = self._cached(key) if use_cache else None
            if cached is not None:
                return cached
            await self._acquire()
            sent = False
            cooldown = 0.0
            try:
                # Another analysis may have populated this cache while we waited for its request.
                cached = self._cached(key) if use_cache else None
                if cached is not None:
                    return cached
                sent = True
                try:
                    response = await client.get(url, params=params, headers=headers)
                except httpx.TransportError:
                    cooldown = min(60.0, self.backoff * 2**attempt)
                    if attempt == self.retries:
                        raise
                    continue
                if response.status_code in RETRYABLE_STATUS:
                    cooldown = max(
                        retry_after_seconds(response.headers.get("Retry-After")), min(60.0, self.backoff * 2**attempt)
                    )
                    if attempt < self.retries:
                        continue
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise RuntimeError("Wikidata returned a non-object JSON response.")
                error = data.get("error")
                if isinstance(error, dict) and error.get("code") in RETRYABLE_API_ERRORS:
                    cooldown = max(
                        retry_after_seconds(response.headers.get("Retry-After")), min(60.0, self.backoff * 2**attempt)
                    )
                    if attempt < self.retries:
                        continue
                # Failed API results must never become a reusable cache entry.
                if use_cache and "error" not in data:
                    self._store(key, data)
                return data
            finally:
                self._release(sent, cooldown)
        raise AssertionError("Unreachable")
