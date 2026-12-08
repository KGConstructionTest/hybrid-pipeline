"""Deterministic Wikidata search, type filtering, and bounded graph retrieval.

No model controls queries or supplies identifiers. Degree filtering concerns retrieved
intermediate nodes, not a global ranking of the complete Wikidata graph.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from itertools import combinations
from typing import Any

import httpx

from ..configuration import float_env, int_env
from ..domain.disambiguation import Candidate, GraphEdge, SemanticCategory
from .wikidata_transport import WikidataRequestPolicy
from .wikidata_typing import BoundedTypeResolver, CandidatePool

PREFIXES = """PREFIX wd: <http://www.wikidata.org/entity/>
"""
DEFAULT_ROOTS = ("Q5", "Q43229", "Q618123", "Q16521", "Q12136", "Q11173", "Q386724", "Q1656682", "Q35120")


def qid(value: str) -> str:
    if not re.fullmatch(r"Q[1-9][0-9]*", value):
        raise ValueError(f"Invalid Wikidata item ID: {value!r}")
    return value


@dataclass(frozen=True)
class WikidataGraphConfig:
    api_url: str = "https://www.wikidata.org/w/api.php"
    sparql_url: str = "https://query.wikidata.org/sparql"
    language: str = "en"
    timeout_seconds: float = 60.0
    category_roots: tuple[str, ...] = DEFAULT_ROOTS
    search_limit: int = 15
    candidate_limit: int = 5
    neighborhood_limit: int = 200
    max_paths: int = 40
    hub_top_k: int = 350
    hub_min_degree: int = 1000
    max_candidates: int = 50
    max_intermediates: int = 100
    request_interval_seconds: float = 2.0
    max_retries: int = 3
    retry_backoff_seconds: float = 5.0
    cache_ttl_seconds: float = 300.0
    cache_max_entries: int = 256
    degree_batch_size: int = 5
    type_max_depth: int = 12
    type_max_nodes: int = 256
    type_max_requests: int = 8
    graph_timeout_seconds: float = 120.0
    user_agent: str = "hybrid-pipelines/1.0 (Wikidata NED research; local Ollama)"

    def __post_init__(self) -> None:
        if not self.category_roots:
            raise ValueError("At least one Wikidata category root is required.")
        for root in self.category_roots:
            qid(root)
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]*", self.language):
            raise ValueError("Invalid Wikidata language code.")
        for name in (
            "search_limit",
            "candidate_limit",
            "neighborhood_limit",
            "max_paths",
            "hub_min_degree",
            "max_candidates",
            "max_intermediates",
            "cache_max_entries",
            "degree_batch_size",
            "type_max_depth",
            "type_max_nodes",
            "type_max_requests",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be positive.")
        if self.search_limit > 50 or len(self.category_roots) > 50 or self.hub_top_k < 0:
            raise ValueError("Search/category batches allow at most 50 items; hub_top_k must be nonnegative.")
        if not 0 <= self.max_retries <= 10 or self.degree_batch_size > 20:
            raise ValueError("max_retries must be between 0 and 10 and degree_batch_size must be at most 20.")
        for name in ("request_interval_seconds", "retry_backoff_seconds", "cache_ttl_seconds"):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a nonnegative finite number.")
        if not math.isfinite(self.graph_timeout_seconds) or self.graph_timeout_seconds <= 0:
            raise ValueError("graph_timeout_seconds must be a positive finite number.")

    @classmethod
    def from_env(cls) -> WikidataGraphConfig:
        defaults = cls()
        return cls(
            api_url=os.getenv("WIKIDATA_API_URL", defaults.api_url),
            sparql_url=os.getenv("WIKIDATA_SPARQL_URL", defaults.sparql_url),
            language=os.getenv("WIKIDATA_LANGUAGE", "en"),
            timeout_seconds=max(1.0, float_env("WIKIDATA_TIMEOUT_SECONDS", 60.0)),
            category_roots=tuple(
                root.strip()
                for root in os.getenv("WIKIDATA_CATEGORY_ROOTS", ",".join(DEFAULT_ROOTS)).split(",")
                if root.strip()
            ),
            search_limit=min(50, max(1, int_env("WIKIDATA_SEARCH_LIMIT", 15))),
            candidate_limit=max(1, int_env("WIKIDATA_CANDIDATE_LIMIT", 5)),
            neighborhood_limit=max(1, int_env("WIKIDATA_NEIGHBORHOOD_LIMIT", 200)),
            max_paths=max(1, int_env("WIKIDATA_MAX_PATHS", 40)),
            hub_top_k=max(0, int_env("WIKIDATA_HUB_TOP_K", 350)),
            hub_min_degree=max(1, int_env("WIKIDATA_HUB_MIN_DEGREE", 1000)),
            max_candidates=max(1, int_env("WIKIDATA_MAX_CANDIDATES", 50)),
            max_intermediates=max(1, int_env("WIKIDATA_MAX_INTERMEDIATES", 100)),
            request_interval_seconds=max(0.0, float_env("WIKIDATA_REQUEST_INTERVAL_SECONDS", 2.0)),
            max_retries=min(10, max(0, int_env("WIKIDATA_MAX_RETRIES", 3))),
            retry_backoff_seconds=max(0.0, float_env("WIKIDATA_RETRY_BACKOFF_SECONDS", 5.0)),
            cache_ttl_seconds=max(0.0, float_env("WIKIDATA_CACHE_TTL_SECONDS", 300.0)),
            cache_max_entries=max(1, int_env("WIKIDATA_CACHE_MAX_ENTRIES", 256)),
            degree_batch_size=min(20, max(1, int_env("WIKIDATA_DEGREE_BATCH_SIZE", 5))),
            type_max_depth=max(1, int_env("WIKIDATA_TYPE_MAX_DEPTH", 12)),
            type_max_nodes=max(1, int_env("WIKIDATA_TYPE_MAX_NODES", 256)),
            type_max_requests=max(1, int_env("WIKIDATA_TYPE_MAX_REQUESTS", 8)),
            graph_timeout_seconds=max(1.0, float_env("WIKIDATA_GRAPH_TIMEOUT_SECONDS", 120.0)),
            user_agent=os.getenv("WIKIDATA_USER_AGENT", defaults.user_agent),
        )


class WikidataGraphClient:
    def __init__(self, config: WikidataGraphConfig):
        self.config = config
        self._requests = WikidataRequestPolicy(
            config.request_interval_seconds,
            config.max_retries,
            config.retry_backoff_seconds,
            config.cache_ttl_seconds,
            config.cache_max_entries,
        )
        self._typing = BoundedTypeResolver(
            self._type_entities,
            config.type_max_depth,
            config.type_max_nodes,
            config.type_max_requests,
            config.cache_ttl_seconds,
            config.cache_max_entries,
        )

    async def _type_entities(self, client: httpx.AsyncClient, ids: list[str]) -> dict[str, Any]:
        return await self._api(client, action="wbgetentities", ids="|".join(ids), props="claims")

    def connect(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self.config.timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": self.config.user_agent},
        )

    async def _api(self, client: httpx.AsyncClient, *, use_cache: bool = True, **params: Any) -> dict[str, Any]:
        try:
            data = await self._requests.get_json(
                client, self.config.api_url, {"format": "json", **params}, use_cache=use_cache
            )
        except httpx.TimeoutException as exc:
            raise TimeoutError(
                f"Wikidata Action API timed out during {params.get('action', 'read')} after bounded retries."
            ) from exc
        if "error" in data:
            raise RuntimeError(f"Wikidata API error: {data['error']}")
        return data

    async def _query(self, client: httpx.AsyncClient, query: str, *, use_cache: bool = True) -> list[dict[str, Any]]:
        try:
            data = await self._requests.get_json(
                client,
                self.config.sparql_url,
                params={"query": PREFIXES + query, "format": "json"},
                headers={"Accept": "application/sparql-results+json"},
                use_cache=use_cache,
            )
        except httpx.TimeoutException as exc:
            operation = (
                "degree counts"
                if "COUNT(*)" in query
                else "connectivity check"
                if "?item" in query
                else "neighborhoods"
            )
            raise TimeoutError(
                f"Wikidata SPARQL timed out while retrieving {operation} after bounded retries."
            ) from exc
        return data["results"]["bindings"]

    async def categories(self, client: httpx.AsyncClient, *, refresh: bool = False) -> list[SemanticCategory]:
        data = await self._api(
            client,
            use_cache=not refresh,
            action="wbgetentities",
            ids="|".join(self.config.category_roots),
            props="labels",
            languages=self.config.language,
            languagefallback=1,
        )
        categories = []
        for root in self.config.category_roots:
            item = data.get("entities", {}).get(root, {})
            labels = list(item.get("labels", {}).values())
            if "missing" in item or not labels:
                raise RuntimeError(f"Wikidata category {root} is missing or has no readable label.")
            categories.append(SemanticCategory(root, labels[0]["value"]))
        return categories

    async def _labels(self, client: httpx.AsyncClient, ids: set[str]) -> dict[str, str]:
        """The query service may lack labels (notably for entities in split graph datasets)."""
        labels = {}
        ordered = sorted(ids)
        for start in range(0, len(ordered), 50):
            batch = ordered[start : start + 50]
            if any(not re.fullmatch(r"[QP][1-9][0-9]*", item) for item in batch):
                raise ValueError("Label lookup requires Wikidata item or property IDs.")
            data = await self._api(
                client,
                action="wbgetentities",
                ids="|".join(batch),
                props="labels",
                languages=self.config.language,
                languagefallback=1,
            )
            for item_id, item in data.get("entities", {}).items():
                available = list(item.get("labels", {}).values())
                if available:
                    labels[item_id] = available[0]["value"]
        return labels

    async def candidates(self, client: httpx.AsyncClient, surface: str, category: str) -> CandidatePool:
        qid(category)
        if category not in self.config.category_roots:
            raise ValueError("Candidate category is outside the configured roots.")
        data = await self._api(
            client,
            action="wbsearchentities",
            search=surface,
            language=self.config.language,
            uselang=self.config.language,
            type="item",
            limit=self.config.search_limit,
        )
        candidates = [
            Candidate(qid(item["id"]), item["label"], item.get("description", ""))
            for item in data.get("search", [])
            if item.get("label")
        ]
        if not candidates:
            return CandidatePool([], {"method": "empty_search", "complete": True})
        # Q35120 is the unrestricted entity fallback. Traversing its universal ancestry
        # is expensive and cannot narrow an already verified pool of Wikidata items.
        if category == "Q35120":
            return CandidatePool(
                list({c.id: c for c in candidates}.values())[: self.config.candidate_limit],
                {"method": "unrestricted_entity", "complete": True},
            )
        return await self._typing.resolve(client, candidates, category, self.config.candidate_limit)

    async def _neighborhood(self, client: httpx.AsyncClient, anchor: str) -> tuple[list[GraphEdge], bool]:
        qid(anchor)
        rows = await self._query(
            client,
            f"""SELECT ?s ?p ?o WHERE {{
          {{ SELECT DISTINCT ?s ?p ?o WHERE {{
            {{ BIND(wd:{anchor} AS ?s) ?s ?p ?o . }} UNION
            {{ BIND(wd:{anchor} AS ?o) ?s ?p ?o . }}
            FILTER(STRSTARTS(STR(?p), "http://www.wikidata.org/prop/direct/P"))
            FILTER(REGEX(STR(?s), "^http://www.wikidata.org/entity/Q[1-9][0-9]*$"))
            FILTER(REGEX(STR(?o), "^http://www.wikidata.org/entity/Q[1-9][0-9]*$"))
          }} LIMIT {self.config.neighborhood_limit + 1} }}
        }} ORDER BY ?s ?p ?o""",
        )
        edges = []
        for row in rows[: self.config.neighborhood_limit]:
            s, p, o = (row[key]["value"].rsplit("/", 1)[-1] for key in ("s", "p", "o"))
            edges.append(
                GraphEdge(
                    qid(s),
                    p,
                    qid(o),
                    row.get("sLabel", {}).get("value", s),
                    row.get("propertyLabel", {}).get("value", p),
                    row.get("oLabel", {}).get("value", o),
                )
            )
        return edges, len(rows) > self.config.neighborhood_limit

    async def _label_paths(
        self, client: httpx.AsyncClient, paths: list[list[GraphEdge]], known_labels: dict[str, str]
    ) -> list[list[GraphEdge]]:
        # Only paths actually sent to the model need labels, not every retrieved neighbor.
        missing_labels = {
            node
            for path in paths
            for edge in path
            for node, label in (
                (edge.subject, edge.subject_label),
                (edge.property, edge.property_label),
                (edge.object, edge.object_label),
            )
            if label == node and node not in known_labels
        }
        labels = dict(known_labels)
        if missing_labels:
            labels.update(await self._labels(client, missing_labels))
        return [
            [
                replace(
                    edge,
                    subject_label=labels.get(edge.subject, edge.subject_label),
                    property_label=labels.get(edge.property, edge.property_label),
                    object_label=labels.get(edge.object, edge.object_label),
                )
                for edge in path
            ]
            for path in paths
        ]

    async def _degrees(self, client: httpx.AsyncClient, nodes: list[str]) -> dict[str, int]:
        # Saturate at the threshold: avoid counting millions of global incoming edges.
        degrees = {}
        for start in range(0, len(nodes), self.config.degree_batch_size):
            batch = nodes[start : start + self.config.degree_batch_size]
            parts = []
            for node in batch:
                parts.append(f"""{{ SELECT DISTINCT ?node ?p ?neighbor ?direction WHERE {{
            BIND(wd:{qid(node)} AS ?node)
            {{ wd:{node} ?p ?neighbor . BIND(0 AS ?direction) }} UNION
            {{ ?neighbor ?p wd:{node} . BIND(1 AS ?direction) }}
            FILTER(STRSTARTS(STR(?p), "http://www.wikidata.org/prop/direct/P"))
            FILTER(REGEX(STR(?neighbor), "^http://www.wikidata.org/entity/Q[1-9][0-9]*$"))
          }} LIMIT {self.config.hub_min_degree} }}""")
            rows = await self._query(
                client, "SELECT ?node (COUNT(*) AS ?degree) WHERE { " + " UNION ".join(parts) + " } GROUP BY ?node"
            )
            degrees.update({node: 0 for node in batch})
            for row in rows:
                node = row["node"]["value"].rsplit("/", 1)[-1]
                if node in degrees:
                    degrees[node] = int(row["degree"]["value"])
        return degrees

    async def paths(
        self,
        client: httpx.AsyncClient,
        pools: dict[int, list[Candidate]],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[list[list[GraphEdge]], dict[str, Any]]:
        ids = sorted({candidate.id for pool in pools.values() for candidate in pool})
        if len(ids) > self.config.max_candidates:
            raise ValueError(f"Candidate graph exceeds WIKIDATA_MAX_CANDIDATES={self.config.max_candidates}.")
        # Only pairs belonging to different mentions are relevant.
        pairs = {
            (min(left.id, right.id), max(left.id, right.id))
            for a, b in combinations(pools, 2)
            for left in pools[a]
            for right in pools[b]
            if left.id != right.id
        }
        if not pairs:
            return [], {
                "scope": "bounded Wikidata neighborhoods",
                "status": "not_needed",
                "excluded_hubs": [],
                "truncated_anchors": [],
            }
        edges = {}
        truncated = []
        errors = []
        unfinished = []
        budget = self.config.graph_timeout_seconds
        if timeout_seconds is not None:
            budget = min(budget, max(0.0, timeout_seconds))
        deadline = asyncio.get_running_loop().time() + budget
        # Sequential queries respect public endpoint capacity and the analysis cancellation budget.
        for index, anchor in enumerate(ids):
            try:
                retrieved, was_truncated = await _bounded_graph_call(
                    deadline, lambda anchor=anchor: self._neighborhood(client, anchor)
                )
            except (TimeoutError, httpx.HTTPError, RuntimeError) as exc:
                errors.append(
                    {"stage": "neighborhood", "resource": anchor, "error": str(exc)[:300] or type(exc).__name__}
                )
                unfinished.append(anchor)
                if asyncio.get_running_loop().time() >= deadline:
                    unfinished.extend(ids[index + 1 :])
                    break
                continue
            if was_truncated:
                truncated.append(anchor)
            for edge in retrieved:
                edges[edge.subject, edge.property, edge.object] = edge
        adjacency: dict[str, dict[str, list[GraphEdge]]] = defaultdict(lambda: defaultdict(list))
        for edge in edges.values():
            adjacency[edge.subject][edge.object].append(edge)
            adjacency[edge.object][edge.subject].append(edge)
        intermediates = sorted(
            {
                middle
                for left, right in pairs
                for middle in adjacency[left].keys() & adjacency[right].keys()
                if middle not in (left, right)
            }
        )
        omitted_intermediates = intermediates[self.config.max_intermediates :]
        intermediates = intermediates[: self.config.max_intermediates]
        hubs = []
        hub_complete = True
        if self.config.hub_top_k and intermediates:
            try:
                degrees = await _bounded_graph_call(deadline, lambda: self._degrees(client, intermediates))
                hubs = [middle for middle in intermediates if degrees[middle] >= self.config.hub_min_degree]
                # All measured degrees saturate at the same threshold; ties are broken by QID.
                hubs = hubs[: self.config.hub_top_k]
            except (TimeoutError, httpx.HTTPError, RuntimeError) as exc:
                hub_complete = False
                errors.append({"stage": "degree", "error": str(exc)[:300] or type(exc).__name__})
        paths = shortest_paths(adjacency, pairs, set(hubs) | set(omitted_intermediates), self.config.max_paths)
        known_labels = {c.id: c.label for pool in pools.values() for c in pool}
        if paths:
            try:
                paths = await _bounded_graph_call(deadline, lambda: self._label_paths(client, paths, known_labels))
            except (TimeoutError, httpx.HTTPError, RuntimeError) as exc:
                errors.append({"stage": "labels", "error": str(exc)[:300] or type(exc).__name__})
                paths = [
                    [
                        replace(
                            edge,
                            subject_label=known_labels.get(edge.subject, edge.subject_label),
                            object_label=known_labels.get(edge.object, edge.object_label),
                        )
                        for edge in path
                    ]
                    for path in paths
                ]
        return paths, {
            "scope": "bounded Wikidata neighborhoods",
            "status": "incomplete" if errors else "complete",
            "errors": errors,
            "unfinished_anchors": unfinished,
            "hub_filter_complete": hub_complete,
            "graph_timeout_seconds": budget,
            "excluded_hubs": hubs,
            "hub_min_degree": self.config.hub_min_degree,
            "hub_ranking": "threshold-qualified intermediates, QID tie break; not global degree ranking",
            "truncated_anchors": truncated,
            "omitted_intermediates": omitted_intermediates,
            "path_limit_reached": len(paths) == self.config.max_paths,
            "neighborhood_sampling": "endpoint-limited sample, sorted after limiting; not exhaustive",
        }

    def health(self) -> dict[str, Any]:
        async def check() -> None:
            async with asyncio.timeout(self.config.timeout_seconds), self.connect() as client:
                await self.categories(client, refresh=True)
                await self._query(client, "SELECT ?item WHERE { VALUES ?item { wd:Q5 } } LIMIT 1", use_cache=False)

        try:
            asyncio.run(check())
            return {"status": "ok", "backend": "Wikidata search and SPARQL"}
        except Exception as exc:
            return {"status": "unavailable", "details": str(exc)}


async def _bounded_graph_call[T](deadline: float, operation: Callable[[], Awaitable[T]]) -> T:
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        raise TimeoutError("Graph retrieval budget exhausted.")
    async with asyncio.timeout(remaining):
        return await operation()


def shortest_paths(
    adjacency: dict[str, dict[str, list[GraphEdge]]],
    pairs: set[tuple[str, str]],
    hubs: set[str],
    limit: int,
) -> list[list[GraphEdge]]:
    """All shortest eligible 1–2 hop paths per pair, bounded across the request."""
    paths = []
    for left, right in sorted(pairs):
        direct = adjacency.get(left, {}).get(right, [])
        if direct:
            paths.extend([edge] for edge in direct)
        else:
            for middle in sorted(adjacency.get(left, {}).keys() & adjacency.get(right, {}).keys() - hubs):
                if middle in (left, right):
                    continue
                for first in adjacency[left][middle]:
                    for second in adjacency[middle][right]:
                        paths.append([first, second])
                        if len(paths) >= limit:
                            return paths[:limit]
        if len(paths) >= limit:
            return paths[:limit]
    return paths
