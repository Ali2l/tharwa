"""Read-only price cache fetch sharing, reuse, failures and clock-driven expiry."""
import asyncio

from requests import Response, Session
from requests.adapters import HTTPAdapter

from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
from mrmrktkt.sleeves.price_cache import PriceCache, cached_prices, get_price_cache


class Prices:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def last_prices(self, symbols):
        self.calls.append(symbols)
        if self.fail:
            raise RuntimeError("prices offline")
        return dict.fromkeys(symbols, 123.0)


async def test_concurrent_callers_share_one_fetch():
    entered, release, second_started = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class WaitingPrices(Prices):
        async def last_prices(self, symbols):
            result = await super().last_prices(symbols)
            entered.set()
            await release.wait()
            return result

    provider = WaitingPrices()

    async def second_call():
        second_started.set()
        return await cached_prices(provider, ["BBB", "AAA"])

    first = asyncio.create_task(cached_prices(provider, ["AAA", "BBB"]))
    await entered.wait()
    second = asyncio.create_task(second_call())
    await second_started.wait()
    release.set()
    assert await asyncio.gather(first, second) == [{"AAA": 123.0, "BBB": 123.0}] * 2
    assert provider.calls == [["AAA", "BBB"]]


async def test_second_call_within_ttl_reuses_prices():
    provider = Prices()
    now = [100.0]
    cache = PriceCache(provider, clock=lambda: now[0])
    provider._valuation_price_cache = cache
    assert await cached_prices(provider, ["AAA", "BBB"]) == {"AAA": 123.0, "BBB": 123.0}
    now[0] += 59
    assert await cached_prices(provider, ["AAA"]) == {"AAA": 123.0}
    assert get_price_cache(provider) is cache
    assert provider.calls == [["AAA", "BBB"]]


async def test_failure_is_cached_as_unavailable_within_ttl():
    provider = Prices()
    provider.fail = True
    now = [100.0]
    cache = PriceCache(provider, clock=lambda: now[0])
    assert await cache.get(["AAA"]) == {}
    provider.fail = False
    now[0] += 59
    assert await cache.get(["AAA"]) == {}
    assert provider.calls == [["AAA"]]


async def test_expiry_fetches_again_and_recovers_from_failure():
    provider = Prices()
    provider.fail = True
    now = [100.0]
    cache = PriceCache(provider, clock=lambda: now[0])
    assert await cache.get(["AAA"]) == {}
    provider.fail = False
    now[0] += 60
    assert await cache.get(["AAA"]) == {"AAA": 123.0}
    now[0] += 60
    assert await cache.get(["AAA"]) == {"AAA": 123.0}
    assert provider.calls == [["AAA"], ["AAA"], ["AAA"]]


async def test_hung_fetch_bounds_each_caller_and_retries_only_after_failure_ttl():
    entered, release = asyncio.Event(), asyncio.Event()

    class WaitingPrices(Prices):
        async def last_prices(self, symbols):
            self.calls.append(symbols)
            if "MISSING" in symbols and self.fail:
                entered.set()
                await release.wait()
                raise RuntimeError("prices offline")
            return dict.fromkeys(symbols, 123.0)

    provider = WaitingPrices()
    now = [100.0]
    cache = PriceCache(provider, clock=lambda: now[0])
    provider._valuation_price_cache = cache
    assert await cache.get(["CACHED"]) == {"CACHED": 123.0}
    provider.fail = True

    async def read(limit):
        started = asyncio.get_running_loop().time()
        prices = await cached_prices(provider, ["CACHED", "MISSING"], timeout=limit)
        assert asyncio.get_running_loop().time() - started < limit + 0.1
        return prices

    callers = [asyncio.create_task(read(limit)) for limit in (0.01, 0.02, 0.03)]
    await asyncio.wait_for(entered.wait(), 0.2)
    inflight = cache._inflight
    try:
        assert await asyncio.wait_for(asyncio.gather(*callers), 0.2) == [
            {"CACHED": 123.0}, {"CACHED": 123.0}, {"CACHED": 123.0},
        ]
        assert provider.calls == [["CACHED"], ["MISSING"]]
        assert not inflight.done()
        # Back-off starts at failure, even when the request outlasts the TTL.
        now[0] += 120
    finally:
        release.set()
        await asyncio.wait_for(inflight, 0.2)

    provider.fail = False
    now[0] += 59
    assert await cache.get(["MISSING"]) == {}
    assert provider.calls == [["CACHED"], ["MISSING"]]
    now[0] += 1
    assert await cache.get(["MISSING"]) == {"MISSING": 123.0}
    assert provider.calls == [["CACHED"], ["MISSING"], ["MISSING"]]


def test_alpaca_session_transport_defaults_and_preserves_request_timeouts(monkeypatch):
    timeouts = []

    def send(self, request, **kwargs):
        timeouts.append(kwargs["timeout"])
        response = Response()
        response.status_code = 200
        response._content = b"{}"
        response.request = request
        response.url = request.url
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    source = AlpacaDailyBars("offline-key", "offline-secret")
    assert isinstance(source._client._session, Session)
    with source._client._session as session:
        session.get("https://data.alpaca.markets/v2/stocks/trades/latest")
        session.get("https://data.alpaca.markets/v2/stocks/trades/latest", timeout=(1, 2))
    assert timeouts == [(5, 20), (1, 2)]
