import asyncio
from collections import defaultdict
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from rdflib import Graph, URIRef, Variable
from rdflib.plugins.sparql.parser import parseQuery

from hybrid_pipelines.domain.disambiguation import Candidate, GraphEdge
from hybrid_pipelines.infrastructure.wikidata_graph import (
    PREFIXES,
    WikidataGraphClient,
    WikidataGraphConfig,
    shortest_paths,
)


def edge(s, o, p="P279"):
    return GraphEdge(s, p, o, s, p, o)


def adjacency(*edges):
    result: dict[str, dict[str, list[GraphEdge]]] = defaultdict(lambda: defaultdict(list))
    for item in edges:
        result[item.subject][item.object].append(item)
        result[item.object][item.subject].append(item)
    return result


def test_shortest_paths_preserve_assertion_direction_when_traversing_backwards():
    first, second = edge("Q2", "Q1"), edge("Q2", "Q3")
    paths = shortest_paths(adjacency(first, second), {("Q1", "Q3")}, set(), 10)
    assert paths == [[first, second]]
    assert paths[0][0].subject == "Q2"


def test_direct_paths_take_precedence_and_hubs_remove_only_intermediate_nodes():
    direct, first, second = edge("Q1", "Q3"), edge("Q1", "Q2"), edge("Q2", "Q3")
    assert shortest_paths(adjacency(direct, first, second), {("Q1", "Q3")}, set(), 10) == [[direct]]
    assert shortest_paths(adjacency(first, second), {("Q1", "Q3")}, {"Q2"}, 10) == []
    assert shortest_paths(adjacency(direct), {("Q1", "Q3")}, {"Q1"}, 10) == [[direct]]


def test_parallel_relationships_and_path_limit():
    a, b = edge("Q1", "Q2", "P31"), edge("Q1", "Q2", "P279")
    assert shortest_paths(adjacency(a, b), {("Q1", "Q2")}, set(), 1) == [[a]]
    assert len(shortest_paths(adjacency(a, b), {("Q1", "Q2")}, set(), 10)) == 2


def test_candidate_search_is_api_grounded_type_filtered_and_rank_preserving():
    graph = WikidataGraphClient(WikidataGraphConfig(category_roots=("Q5",), candidate_limit=2))
    queries = []

    def transport(request):
        if request.url.params.get("action") == "wbgetentities":
            claim = {"mainsnak": {"snaktype": "value", "datavalue": {"value": {"id": "Q5"}}}}
            return httpx.Response(
                200,
                json={
                    "entities": {
                        "Q42": {"claims": {"P31": [claim]}},
                        "Q11806": {"claims": {"P31": [claim]}},
                        "Q123": {"claims": {}},
                    }
                },
            )
        if request.url.params.get("action") == "wbsearchentities":
            assert request.url.params["search"] == 'Adams" } UNION { malicious'
            return httpx.Response(
                200,
                json={
                    "search": [
                        {"id": "Q42", "label": "Douglas Adams"},
                        {"id": "Q123", "label": "Wrong category"},
                        {"id": "Q11806", "label": "John Adams"},
                    ]
                },
            )
        query = request.url.params["query"]
        parseQuery(query)
        queries.append(query)
        return httpx.Response(
            200,
            json={
                "results": {
                    "bindings": [
                        {"item": {"value": "http://www.wikidata.org/entity/Q11806"}},
                        {"item": {"value": "http://www.wikidata.org/entity/Q42"}},
                    ]
                }
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            return await graph.candidates(client, 'Adams" } UNION { malicious', "Q5")

    result = asyncio.run(run())
    assert [c.id for c in result] == ["Q42", "Q11806"]
    assert queries == []
    assert result.retrieval["complete"]


def test_real_neighborhood_and_degree_queries_parse_and_keep_direction():
    graph = WikidataGraphClient(WikidataGraphConfig(neighborhood_limit=1))
    queries = []

    def transport(request):
        query = request.url.params["query"]
        parseQuery(query)
        queries.append(query)
        if "COUNT(*)" in query:
            rows = [{"node": {"value": "http://www.wikidata.org/entity/Q350"}, "degree": {"value": "1000"}}]
        else:
            row = {
                key: {"value": value}
                for key, value in {
                    "s": "http://www.wikidata.org/entity/Q42",
                    "p": "http://www.wikidata.org/prop/direct/P19",
                    "o": "http://www.wikidata.org/entity/Q350",
                    "sLabel": "Douglas Adams",
                    "propertyLabel": "place of birth",
                    "oLabel": "Cambridge",
                }.items()
            }
            rows = [row, row]
        return httpx.Response(200, json={"results": {"bindings": rows}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            edges, truncated = await graph._neighborhood(client, "Q42")
            assert truncated
            assert edges[0].subject == "Q42" and edges[0].object == "Q350"
            assert edges[0].property_label == "place of birth"
            assert await graph._degrees(client, ["Q350"]) == {"Q350": 1000}

    asyncio.run(run())
    assert "LIMIT 2" in queries[0]
    assert "SERVICE" not in queries[0]
    assert queries[0].index("LIMIT 2") < queries[0].index("ORDER BY")
    assert "LIMIT 1000" in queries[1]


def test_graph_filters_hubs_and_reports_truncated_anchors():
    graph = WikidataGraphClient(WikidataGraphConfig())
    graph._neighborhood = AsyncMock(side_effect=[([edge("Q1", "Q2")], True), ([edge("Q2", "Q3")], False)])
    graph._degrees = AsyncMock(return_value={"Q2": 1000})
    paths, metadata = asyncio.run(graph.paths(MagicMock(), {0: [Candidate("Q1", "a")], 1: [Candidate("Q3", "b")]}))
    assert paths == []
    assert metadata["excluded_hubs"] == ["Q2"]
    assert metadata["truncated_anchors"] == ["Q1"]


def test_missing_query_service_labels_are_hydrated_from_action_api():
    graph = WikidataGraphClient(WikidataGraphConfig())

    def transport(request):
        if request.url.params.get("action") == "wbgetentities":
            assert request.url.params["ids"] == "Q42"
            return httpx.Response(200, json={"entities": {"Q42": {"labels": {"en": {"value": "Douglas Adams"}}}}})
        row = {
            key: {"value": value}
            for key, value in {
                "s": "http://www.wikidata.org/entity/Q42",
                "sLabel": "Q42",
                "p": "http://www.wikidata.org/prop/direct/P19",
                "propertyLabel": "place of birth",
                "o": "http://www.wikidata.org/entity/Q350",
                "oLabel": "Cambridge",
            }.items()
        }
        return httpx.Response(200, json={"results": {"bindings": [row]}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            paths = await graph._label_paths(
                client, [[GraphEdge("Q42", "P19", "Q350", "Q42", "place of birth", "Cambridge")]], {}
            )
            assert paths[0][0].subject_label == "Douglas Adams"

    asyncio.run(run())


def test_intermediate_budget_is_explicit_and_omitted_nodes_do_not_create_paths():
    graph = WikidataGraphClient(WikidataGraphConfig(max_intermediates=1, hub_top_k=0))
    graph._labels = AsyncMock(return_value={})
    graph._neighborhood = AsyncMock(
        side_effect=[
            ([edge("Q1", "Q2"), edge("Q1", "Q4")], False),
            ([edge("Q2", "Q3"), edge("Q4", "Q3")], False),
        ]
    )
    paths, metadata = asyncio.run(graph.paths(MagicMock(), {0: [Candidate("Q1", "a")], 1: [Candidate("Q3", "b")]}))
    assert len(paths) == 1
    assert paths[0][0].object == "Q2"
    assert metadata["omitted_intermediates"] == ["Q4"]


def test_single_mention_does_not_query_paths_between_its_own_candidates():
    graph = WikidataGraphClient(WikidataGraphConfig())
    graph._neighborhood = AsyncMock()
    paths, _ = asyncio.run(graph.paths(MagicMock(), {0: [Candidate("Q1", "a"), Candidate("Q2", "b")]}))
    assert paths == []
    graph._neighborhood.assert_not_awaited()


def test_graph_budget_returns_explicit_incomplete_context_without_using_whole_analysis_budget():
    graph = WikidataGraphClient(WikidataGraphConfig(graph_timeout_seconds=0.01))

    async def slow(client, anchor):
        await asyncio.sleep(5)
        return [], False

    graph._neighborhood = AsyncMock(side_effect=slow)
    paths, metadata = asyncio.run(
        graph.paths(MagicMock(), {0: [Candidate("Q1", "first")], 1: [Candidate("Q3", "last")]})
    )
    assert paths == []
    assert metadata["status"] == "incomplete"
    assert metadata["unfinished_anchors"] == ["Q1", "Q3"]
    assert metadata["errors"][0]["stage"] == "neighborhood"


def test_exhausted_parent_retrieval_budget_prevents_graph_network_calls():
    graph = WikidataGraphClient(WikidataGraphConfig())
    graph._neighborhood = AsyncMock()
    paths, metadata = asyncio.run(
        graph.paths(MagicMock(), {0: [Candidate("Q1", "first")], 1: [Candidate("Q3", "last")]}, timeout_seconds=0)
    )
    assert paths == []
    assert metadata["status"] == "incomplete"
    assert metadata["graph_timeout_seconds"] == 0
    assert metadata["unfinished_anchors"] == ["Q1", "Q3"]
    graph._neighborhood.assert_not_awaited()


def test_partial_remote_graph_errors_preserve_only_actual_retrieved_paths():
    graph = WikidataGraphClient(WikidataGraphConfig(hub_top_k=0))
    graph._neighborhood = AsyncMock(side_effect=[TimeoutError("remote unavailable"), ([edge("Q1", "Q3")], False)])
    graph._labels = AsyncMock(return_value={})
    paths, metadata = asyncio.run(
        graph.paths(MagicMock(), {0: [Candidate("Q1", "first")], 1: [Candidate("Q3", "last")]})
    )
    assert len(paths) == 1
    assert paths[0][0].subject == "Q1"
    assert metadata["status"] == "incomplete"
    assert metadata["unfinished_anchors"] == ["Q1"]


def test_unavailable_degree_service_is_reported_without_fabricating_hub_counts():
    graph = WikidataGraphClient(WikidataGraphConfig())
    graph._neighborhood = AsyncMock(side_effect=[([edge("Q1", "Q2")], False), ([edge("Q2", "Q3")], False)])
    graph._degrees = AsyncMock(side_effect=TimeoutError("degree unavailable"))
    graph._labels = AsyncMock(return_value={})
    paths, metadata = asyncio.run(
        graph.paths(MagicMock(), {0: [Candidate("Q1", "first")], 1: [Candidate("Q3", "last")]})
    )
    assert len(paths) == 1
    assert metadata["excluded_hubs"] == []
    assert not metadata["hub_filter_complete"]
    assert metadata["status"] == "incomplete"


@pytest.mark.parametrize(
    "options",
    [
        {"category_roots": ()},
        {"category_roots": ("Q1 } UNION {",)},
        {"language": 'en" }'},
        {"search_limit": 51},
        {"candidate_limit": 0},
    ],
)
def test_unsafe_or_invalid_configuration_is_rejected(options):
    with pytest.raises(ValueError):
        WikidataGraphConfig(**options)


def test_api_errors_are_not_silently_treated_as_empty_candidates():
    graph = WikidataGraphClient(WikidataGraphConfig(max_retries=0))

    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"error": {"code": "maxlag"}}))
        async with httpx.AsyncClient(transport=transport) as client:
            await graph.candidates(client, "Adams", "Q5")

    with pytest.raises(RuntimeError, match="maxlag"):
        asyncio.run(run())


def test_degree_query_uses_valid_prefixes():
    parseQuery(PREFIXES + "SELECT ?x WHERE { VALUES ?x { wd:Q5 } }")


def test_unrestricted_entity_category_does_not_query_universal_ancestry():
    graph = WikidataGraphClient(WikidataGraphConfig())
    graph._api = AsyncMock(return_value={"search": [{"id": "Q42", "label": "Douglas Adams"}]})
    graph._query = AsyncMock()
    result = asyncio.run(graph.candidates(MagicMock(), "Adams", "Q35120"))
    assert [candidate.id for candidate in result] == ["Q42"]
    graph._query.assert_not_awaited()


def test_explicit_human_claims_avoid_sparql_and_preserve_search_order():
    graph = WikidataGraphClient(WikidataGraphConfig())
    claim = {"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"value": {"id": "Q5"}}}}
    graph._api = AsyncMock(
        side_effect=[
            {"search": [{"id": "Q42", "label": "Douglas Adams"}, {"id": "Q11806", "label": "John Adams"}]},
            {"entities": {"Q42": {"claims": {"P31": [claim]}}, "Q11806": {"claims": {"P31": [claim]}}}},
        ]
    )
    graph._query = AsyncMock()
    candidates = asyncio.run(graph.candidates(MagicMock(), "Adams", "Q5"))
    assert [candidate.id for candidate in candidates] == ["Q42", "Q11806"]
    assert graph._api.await_count == 2
    graph._query.assert_not_awaited()


def test_deprecated_claims_do_not_prove_category_membership():
    graph = WikidataGraphClient(WikidataGraphConfig())
    claim = {"rank": "deprecated", "mainsnak": {"snaktype": "value", "datavalue": {"value": {"id": "Q5"}}}}
    graph._api = AsyncMock(
        side_effect=[
            {"search": [{"id": "Q42", "label": "Adams"}]},
            {"entities": {"Q42": {"claims": {"P31": [claim]}}}},
        ]
    )
    graph._query = AsyncMock(return_value=[])
    assert asyncio.run(graph.candidates(MagicMock(), "Adams", "Q5")) == []
    graph._query.assert_not_awaited()


def test_only_selected_paths_need_remote_labels():
    graph = WikidataGraphClient(WikidataGraphConfig(hub_top_k=0))
    graph._neighborhood = AsyncMock(
        side_effect=[
            ([edge("Q1", "Q2"), edge("Q1", "Q99")], False),
            ([edge("Q2", "Q3")], False),
        ]
    )
    graph._labels = AsyncMock(return_value={"Q2": "bridge", "P279": "subclass of"})
    paths, _ = asyncio.run(graph.paths(MagicMock(), {0: [Candidate("Q1", "first")], 1: [Candidate("Q3", "last")]}))
    assert graph._labels.await_args is not None
    requested = graph._labels.await_args.args[1]
    assert requested == {"Q2", "P279"}
    assert paths[0][0].subject_label == "first"
    assert paths[0][1].object_label == "last"
    assert paths[0][0].object_label == "bridge"


@pytest.mark.parametrize("operation", ["api", "sparql"])
def test_timeout_details_identify_the_remote_operation(operation):
    graph = WikidataGraphClient(WikidataGraphConfig())
    graph._requests.get_json = AsyncMock(side_effect=httpx.ReadTimeout(""))
    with pytest.raises(
        TimeoutError,
        match="Wikidata Action API timed out during wbsearchentities"
        if operation == "api"
        else "Wikidata SPARQL timed out while retrieving neighborhoods",
    ):
        if operation == "api":
            asyncio.run(graph._api(MagicMock(), action="wbsearchentities"))
        else:
            asyncio.run(graph._query(MagicMock(), "SELECT ?s ?p ?o WHERE {}"))


def test_degree_queries_batch_nodes_with_a_separate_limit_for_each_node():
    graph = WikidataGraphClient(WikidataGraphConfig(degree_batch_size=2))
    queries = []

    async def query(client, text):
        parseQuery(PREFIXES + text)
        queries.append(text)
        return []

    graph._query = AsyncMock(side_effect=query)
    result = asyncio.run(graph._degrees(MagicMock(), ["Q1", "Q2", "Q3"]))
    assert result == {"Q1": 0, "Q2": 0, "Q3": 0}
    assert len(queries) == 2
    assert queries[0].count("LIMIT 1000") == 2
    assert queries[1].count("LIMIT 1000") == 1


def test_public_request_policy_settings_load_and_clamp_environment(monkeypatch):
    monkeypatch.setenv("WIKIDATA_REQUEST_INTERVAL_SECONDS", "5")
    monkeypatch.setenv("WIKIDATA_MAX_RETRIES", "99")
    monkeypatch.setenv("WIKIDATA_RETRY_BACKOFF_SECONDS", "7")
    monkeypatch.setenv("WIKIDATA_CACHE_TTL_SECONDS", "0")
    monkeypatch.setenv("WIKIDATA_CACHE_MAX_ENTRIES", "32")
    monkeypatch.setenv("WIKIDATA_DEGREE_BATCH_SIZE", "99")
    config = WikidataGraphConfig.from_env()
    assert config.request_interval_seconds == 5
    assert config.max_retries == 10
    assert config.retry_backoff_seconds == 7
    assert config.cache_ttl_seconds == 0
    assert config.cache_max_entries == 32
    assert config.degree_batch_size == 20


def test_batched_degree_aggregation_keeps_counts_separate_and_saturated():
    graph = WikidataGraphClient(WikidataGraphConfig(degree_batch_size=5, hub_min_degree=2))
    data = Graph()
    for s, p, o in (("Q1", "P31", "Q8"), ("Q2", "P31", "Q8"), ("Q2", "P279", "Q9"), ("Q2", "P279", "Q10")):
        data.add(
            (
                URIRef(f"http://www.wikidata.org/entity/{s}"),
                URIRef(f"http://www.wikidata.org/prop/direct/{p}"),
                URIRef(f"http://www.wikidata.org/entity/{o}"),
            )
        )

    async def query(client, text):
        return [
            {"node": {"value": str(row[Variable("node")])}, "degree": {"value": str(row[Variable("degree")])}}
            for row in data.query(PREFIXES + text).bindings
        ]

    graph._query = AsyncMock(side_effect=query)
    assert asyncio.run(graph._degrees(MagicMock(), ["Q1", "Q2", "Q3"])) == {"Q1": 1, "Q2": 2, "Q3": 0}
