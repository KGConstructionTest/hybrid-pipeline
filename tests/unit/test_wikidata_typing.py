import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from hybrid_pipelines.domain.disambiguation import Candidate
from hybrid_pipelines.infrastructure import wikidata_typing
from hybrid_pipelines.infrastructure.wikidata_typing import BoundedTypeResolver, truthy_item_targets


def claim(target, rank="normal"):
    return {"rank": rank, "mainsnak": {"snaktype": "value", "datavalue": {"value": {"id": target}}}}


def resolver(items, **overrides):
    async def fetch(client, ids):
        return {"entities": {node: items[node] for node in ids if node in items}}

    mock = AsyncMock(side_effect=fetch)
    options = {"max_depth": 12, "max_nodes": 256, "max_requests": 8, "cache_ttl": 300, "cache_size": 256, **overrides}
    return BoundedTypeResolver(mock, **options), mock


def test_direct_instance_subclass_and_root_matches_preserve_search_order():
    typing, fetch = resolver(
        {"Q11": {"claims": {"P31": [claim("Q9000")]}}, "Q12": {"claims": {"P279": [claim("Q9000")]}}}
    )
    candidates = [Candidate("Q12", "EntityB"), Candidate("Q9000", "Root"), Candidate("Q11", "EntityA")]
    result = asyncio.run(typing.resolve(MagicMock(), candidates, "Q9000", 5))
    assert [item.id for item in result] == ["Q12", "Q9000", "Q11"]
    assert result.retrieval["complete"]
    assert fetch.await_count == 1


def test_multihop_class_ancestry_is_retrieved_in_bounded_batches():
    typing, fetch = resolver(
        {
            "Q11": {"claims": {"P31": [claim("Q20")]}},
            "Q20": {"claims": {"P279": [claim("Q21")]}},
            "Q21": {"claims": {"P279": [claim("Q9000")]}},
        }
    )
    result = asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "EntityA")], "Q9000", 5))
    assert [item.id for item in result] == ["Q11"]
    assert fetch.await_count == 3


def test_class_metatype_links_do_not_replace_subclass_ancestry():
    typing, _ = resolver({"Q11": {"claims": {"P31": [claim("Q20")]}}, "Q20": {"claims": {"P31": [claim("Q9000")]}}})
    result = asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "EntityA")], "Q9000", 5))
    assert result == []
    assert result.retrieval["complete"]


def test_preferred_rank_takes_precedence_and_deprecated_assertions_are_ignored():
    item = {"claims": {"P31": [claim("Q100", "normal"), claim("Q101", "preferred"), claim("Q102", "deprecated")]}}
    assert truthy_item_targets(item, "P31") == {"Q101"}


@pytest.mark.parametrize(
    "options,limit", [({"max_depth": 1}, "depth"), ({"max_requests": 1}, "requests"), ({"max_nodes": 1}, "nodes")]
)
def test_limits_never_accept_an_unproved_category_match(options, limit):
    typing, _ = resolver(
        {"Q11": {"claims": {"P31": [claim("Q20")]}}, "Q20": {"claims": {"P279": [claim("Q9000")]}}}, **options
    )
    result = asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "EntityA")], "Q9000", 5))
    assert result == []
    assert not result.retrieval["complete"]
    assert limit in result.retrieval["limits_reached"]
    assert result.retrieval["unverified_candidate_ids"] == ["Q11"]


def test_cycles_terminate_without_inventing_membership():
    typing, fetch = resolver(
        {
            "Q11": {"claims": {"P31": [claim("Q20")]}},
            "Q20": {"claims": {"P279": [claim("Q21")]}},
            "Q21": {"claims": {"P279": [claim("Q20")]}},
        }
    )
    result = asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "EntityA")], "Q9000", 5))
    assert result == []
    assert result.retrieval["complete"]
    assert fetch.await_count == 3


def test_missing_remote_entities_are_reported_as_incomplete_not_as_proofs():
    typing, _ = resolver({})
    result = asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "EntityA")], "Q9000", 5))
    assert result == []
    assert not result.retrieval["complete"]
    assert result.retrieval["missing_nodes"] == ["Q11"]


def test_per_node_cache_reuses_ancestry_across_different_candidate_searches():
    typing, fetch = resolver(
        {
            "Q11": {"claims": {"P31": [claim("Q20")]}},
            "Q12": {"claims": {"P31": [claim("Q20")]}},
            "Q20": {"claims": {"P279": [claim("Q9000")]}},
        }
    )
    for node in ("Q11", "Q12"):
        result = asyncio.run(typing.resolve(MagicMock(), [Candidate(node, "Entity")], "Q9000", 5))
        assert len(result) == 1
    assert fetch.await_count == 3


def test_type_cache_obeys_expiration(monkeypatch):
    now = [0]
    monkeypatch.setattr(wikidata_typing, "monotonic", lambda: now[0])
    typing, fetch = resolver({"Q11": {"claims": {"P31": [claim("Q9000")]}}}, cache_ttl=10)
    for timestamp in (0, 1, 11):
        now[0] = timestamp
        asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "Entity")], "Q9000", 5))
    assert fetch.await_count == 2


def test_api_batches_never_exceed_fifty_entities():
    items = {f"Q{node}": {"claims": {"P31": [claim("Q9000")]}} for node in range(100, 155)}
    typing, fetch = resolver(items)
    result = asyncio.run(typing.resolve(MagicMock(), [Candidate(node, "Entity") for node in items], "Q9000", 100))
    assert len(result) == 55
    assert [len(call.args[1]) for call in fetch.await_args_list] == [50, 5]


def test_failed_api_reads_are_not_replaced_by_guessed_candidates():
    typing, fetch = resolver({})
    fetch.side_effect = RuntimeError("remote read failed")
    with pytest.raises(RuntimeError, match="remote read failed"):
        asyncio.run(typing.resolve(MagicMock(), [Candidate("Q11", "Entity")], "Q9000", 5))
