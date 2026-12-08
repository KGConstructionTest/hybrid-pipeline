"""Bounded, evidence-only P31/P279 membership checks using batched Action API reads."""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from threading import Lock
from time import monotonic
from typing import Any

import httpx

from ..domain.disambiguation import Candidate

TypeEdges = tuple[frozenset[str], frozenset[str]]


class CandidatePool(list[Candidate]):
    def __init__(self, candidates: list[Candidate], retrieval: dict[str, Any]):
        super().__init__(candidates)
        self.retrieval = retrieval


def truthy_item_targets(item: dict[str, Any], property_id: str) -> frozenset[str]:
    claims = [claim for claim in item.get("claims", {}).get(property_id, []) if claim.get("rank") != "deprecated"]
    preferred = [claim for claim in claims if claim.get("rank") == "preferred"]
    targets = set()
    for claim in preferred or claims:
        snak = claim.get("mainsnak", {})
        value = snak.get("datavalue", {}).get("value")
        if snak.get("snaktype") == "value" and isinstance(value, dict):
            target = value.get("id")
            if isinstance(target, str) and re.fullmatch(r"Q[1-9][0-9]*", target):
                targets.add(target)
    return frozenset(targets)


class BoundedTypeResolver:
    def __init__(
        self,
        fetch: Callable[[httpx.AsyncClient, list[str]], Awaitable[dict[str, Any]]],
        max_depth: int,
        max_nodes: int,
        max_requests: int,
        cache_ttl: float,
        cache_size: int,
    ):
        self.fetch = fetch
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.max_requests = max_requests
        self.cache_ttl = cache_ttl
        self.cache_size = cache_size
        self._lock = Lock()
        self._cache: OrderedDict[str, tuple[float, TypeEdges]] = OrderedDict()

    def _cached(self, node: str) -> TypeEdges | None:
        with self._lock:
            value = self._cache.get(node)
            if value is None:
                return None
            expires, edges = value
            if expires <= monotonic():
                del self._cache[node]
                return None
            self._cache.move_to_end(node)
            return edges

    def _store(self, node: str, edges: TypeEdges) -> None:
        if self.cache_ttl <= 0:
            return
        with self._lock:
            self._cache[node] = (monotonic() + self.cache_ttl, edges)
            self._cache.move_to_end(node)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)

    async def resolve(
        self, client: httpx.AsyncClient, candidates: list[Candidate], category: str, limit: int
    ) -> CandidatePool:
        allowed = {candidate.id for candidate in candidates if candidate.id == category}
        frontiers = {candidate.id: {candidate.id} for candidate in candidates if candidate.id not in allowed}
        visited: dict[str, set[str]] = {node: set() for node in frontiers}
        known: dict[str, TypeEdges] = {}
        missing = set()
        limits: set[str] = set()
        requests = 0
        checked: set[str] = set()
        for depth in range(self.max_depth):
            needed = sorted(set().union(*frontiers.values())) if frontiers else []
            if not needed:
                break
            fresh = [node for node in needed if node not in checked]
            capacity = self.max_nodes - len(checked)
            if len(fresh) > capacity:
                limits.add("nodes")
            for node in fresh[:capacity]:
                checked.add(node)
                cached = self._cached(node)
                if cached is not None:
                    known[node] = cached
            pending = [node for node in needed if node in checked and node not in known and node not in missing]
            for offset in range(0, len(pending), 50):
                if requests >= self.max_requests:
                    limits.add("requests")
                    break
                batch = pending[offset : offset + 50]
                requests += 1
                data = await self.fetch(client, batch)
                entities = data.get("entities", {})
                for node in batch:
                    item = entities.get(node)
                    if not isinstance(item, dict) or "missing" in item:
                        missing.add(node)
                        continue
                    edges = (truthy_item_targets(item, "P31"), truthy_item_targets(item, "P279"))
                    known[node] = edges
                    self._store(node, edges)
            following = {}
            for candidate_id, frontier in frontiers.items():
                next_nodes: set[str] = set()
                for node in frontier:
                    visited[candidate_id].add(node)
                    if node not in known:
                        continue
                    instances, parents = known[node]
                    # P31 is allowed only on the candidate's first edge. Class
                    # ancestry follows P279 exclusively, not metaclass P31 links.
                    next_nodes.update(parents | instances if depth == 0 else parents)
                if category in next_nodes:
                    allowed.add(candidate_id)
                    continue
                next_nodes -= visited[candidate_id]
                if next_nodes:
                    following[candidate_id] = next_nodes
            frontiers = following
        if frontiers:
            limits.add("depth")
        metadata = {
            "method": "bounded_action_api_p31_p279",
            "complete": not limits and not missing,
            "limits_reached": sorted(limits),
            "checked_nodes": len(checked),
            "api_batches": requests,
            "missing_nodes": sorted(missing),
            "max_depth": self.max_depth,
            "unverified_candidate_ids": [candidate.id for candidate in candidates if candidate.id not in allowed],
        }
        return CandidatePool(
            list({candidate.id: candidate for candidate in candidates if candidate.id in allowed}.values())[:limit],
            metadata,
        )
