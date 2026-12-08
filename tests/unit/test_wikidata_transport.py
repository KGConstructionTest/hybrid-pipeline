import asyncio
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from threading import Barrier, Lock
from time import monotonic
from typing import Any

import httpx
import pytest

from hybrid_pipelines.infrastructure import wikidata_transport
from hybrid_pipelines.infrastructure.wikidata_transport import WikidataRequestPolicy, retry_after_seconds


@pytest.fixture
def clock(monkeypatch):
    state: dict[str, Any] = {"now": 0.0, "sleeps": []}

    async def sleep(delay):
        state["now"] += delay
        state["sleeps"].append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(wikidata_transport, "monotonic", lambda: state["now"])
    monkeypatch.setattr(wikidata_transport, "async_sleep", sleep)
    return state


def policy(**options):
    return WikidataRequestPolicy(
        **{"interval": 2, "retries": 3, "backoff": 5, "cache_ttl": 300, "cache_size": 2, **options}
    )


def test_spacing_and_cache_are_shared_across_separate_analysis_event_loops(clock):
    requests = []
    pacing = policy()

    def transport(request):
        requests.append(clock["now"])
        return httpx.Response(200, json={"result": 1})

    async def run(query):
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            return await pacing.get_json(client, "https://example.test/api", {"query": query})

    asyncio.run(run("a"))
    asyncio.run(run("b"))
    asyncio.run(run("a"))
    assert requests == [0, 2]


def test_429_retry_after_controls_the_shared_wait(clock):
    requests = []

    def transport(request):
        requests.append(clock["now"])
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"ok": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            result = await policy().get_json(client, "https://example.test/api", {})
            assert result == {"ok": True}

    asyncio.run(run())
    assert requests == [0, 7]


def test_transient_502_errors_use_exponential_backoff(clock):
    requests = []

    def transport(request):
        requests.append(clock["now"])
        return httpx.Response(502) if len(requests) < 3 else httpx.Response(200, json={"ok": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            await policy().get_json(client, "https://example.test/sparql", {})

    asyncio.run(run())
    assert requests == [0, 5, 15]


def test_api_maxlag_is_retried_even_with_http_200(clock):
    requests = []

    def transport(request):
        requests.append(clock["now"])
        if len(requests) == 1:
            return httpx.Response(200, json={"error": {"code": "maxlag"}}, headers={"Retry-After": "9"})
        return httpx.Response(200, json={"entities": {}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            await policy().get_json(client, "https://example.test/api", {})

    asyncio.run(run())
    assert requests == [0, 9]


def test_retries_are_bounded_and_exhausted_errors_are_not_cached(clock):
    requests = []
    pacing = policy(retries=1)

    def transport(request):
        requests.append(clock["now"])
        return httpx.Response(503) if len(requests) <= 2 else httpx.Response(200, json={"ok": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await pacing.get_json(client, "https://example.test/api", {})
            await pacing.get_json(client, "https://example.test/api", {})

    asyncio.run(run())
    assert requests == [0, 5, 15]


def test_permanent_http_error_is_not_retried(clock):
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(400)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await policy().get_json(client, "https://example.test/api", {})

    asyncio.run(run())
    assert len(requests) == 1


def test_transport_failure_is_retried(clock):
    requests = []

    def transport(request):
        requests.append(clock["now"])
        if len(requests) == 1:
            raise httpx.ConnectError("temporary", request=request)
        return httpx.Response(200, json={"ok": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            await policy().get_json(client, "https://example.test/api", {})

    asyncio.run(run())
    assert requests == [0, 5]


def test_cache_expires_and_preserves_values_against_caller_mutation(clock):
    requests = []
    pacing = policy(cache_ttl=10)

    def transport(request):
        requests.append(request)
        return httpx.Response(200, json={"nested": {"value": 1}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            result = await pacing.get_json(client, "https://example.test/api", {})
            result["nested"]["value"] = 99
            assert (await pacing.get_json(client, "https://example.test/api", {}))["nested"]["value"] == 1
            clock["now"] = 11
            await pacing.get_json(client, "https://example.test/api", {})

    asyncio.run(run())
    assert len(requests) == 2


def test_cache_has_a_bounded_lru_and_health_reads_can_bypass_it(clock):
    requests = []
    pacing = policy()

    def transport(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            for key in ("a", "b", "a", "c", "b"):
                await pacing.get_json(client, "https://example.test/api", {"key": key})
            await pacing.get_json(client, "https://example.test/api", {"key": "b"}, use_cache=False)

    asyncio.run(run())
    assert len(requests) == 5


def test_concurrent_duplicate_queries_wait_for_and_reuse_the_first_result(clock):
    requests = []
    pacing = policy()

    async def transport(request):
        requests.append(request)
        await asyncio.sleep(0)
        return httpx.Response(200, json={"ok": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            results = await asyncio.gather(*(pacing.get_json(client, "https://example.test/api", {}) for _ in range(2)))
            assert results == [{"ok": True}, {"ok": True}]

    asyncio.run(run())
    assert len(requests) == 1


def test_analysis_cancellation_releases_the_shared_request_slot():
    pacing = policy(interval=0)

    async def transport(request):
        await asyncio.Event().wait()
        return httpx.Response(200, json={})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.01):
                    await pacing.get_json(client, "https://example.test/api", {})
        assert not pacing._active
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True}))
        ) as client:
            assert await pacing.get_json(client, "https://example.test/api", {}) == {"ok": True}

    asyncio.run(run())


def test_simultaneous_analysis_threads_share_one_paced_request_gate():
    pacing = policy(interval=0.01, cache_ttl=0)
    barrier = Barrier(2)
    lock = Lock()
    state = {"active": 0, "max_active": 0}
    timings = []

    async def transport(request):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            timings.append(("start", monotonic()))
        await asyncio.sleep(0.01)
        with lock:
            state["active"] -= 1
            timings.append(("end", monotonic()))
        return httpx.Response(200, json={"ok": True})

    async def run(query):
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            barrier.wait(timeout=2)
            return await pacing.get_json(client, "https://example.test/api", {"query": query})

    def analyze(query):
        return asyncio.run(run(query))

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(analyze, ("a", "b"))) == [{"ok": True}, {"ok": True}]
    assert state["max_active"] == 1
    assert [event for event, _ in timings] == ["start", "end", "start", "end"]
    assert timings[2][1] - timings[1][1] >= 0.01


def test_request_deadline_cancels_a_long_retry_after_wait(monkeypatch):
    requests = []
    waits = []
    pacing = policy()

    async def sleep(delay):
        waits.append(delay)
        await asyncio.Event().wait()

    monkeypatch.setattr(wikidata_transport, "async_sleep", sleep)

    def transport(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.01):
                    await pacing.get_json(client, "https://example.test/api", {})
        assert not pacing._active

    asyncio.run(run())
    assert len(requests) == 1
    assert waits == [60.0]


@pytest.mark.parametrize("header,expected", [(None, 0), ("7", 7), ("-2", 0), ("nan", 0), ("bad", 0)])
def test_retry_after_parsing_handles_missing_or_invalid_values(header, expected):
    assert retry_after_seconds(header) == expected


def test_retry_after_accepts_http_dates(monkeypatch):
    monkeypatch.setattr(wikidata_transport, "walltime", lambda: 1000)
    assert retry_after_seconds(formatdate(1007, usegmt=True)) == 7
