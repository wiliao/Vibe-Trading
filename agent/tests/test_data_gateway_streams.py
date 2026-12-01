"""Bounded subscriptions, event identity, cancellation and full-chain coverage."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.data_gateway.config import Config
from src.data_gateway.streams import StreamHub, Topic


def test_capacity_failure_is_atomic_and_sse_close_releases_topics(tmp_path):
    async def run():
        hub = StreamHub(SimpleNamespace(config=replace(Config(tmp_path), stream_topics=1)))
        listener = hub.subscribe([Topic.parse("bars:AAPL.US:1m")])
        with pytest.raises(ValueError):
            hub.subscribe([Topic.parse("bars:MSFT.US:1m")])
        assert hub.status()["clients"] == 1

        async def connected():
            return False

        stream = hub.events(listener, connected)
        assert "retry:" in await anext(stream)
        await stream.aclose()
        assert not hub.channels and not hub.listeners
        await hub.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "topic", ["options:../etc", "options:AAPL:0", "quotes:SHOP.TO", "bars:", "bars:local:file.csv", "options:AAPL:abc"]
)
def test_unknown_market_and_wildcard_are_not_silently_subscribed(topic):
    with pytest.raises(ValueError):
        Topic.parse(topic)


def test_bar_topics_preserve_case_sensitive_intervals_and_never_subscribe_local_files():
    assert Topic.parse("bars:AAPL.US:1m").interval == "1m"
    assert Topic.parse("bars:AAPL.US:1M").interval == "1M"
    assert Topic.parse("bars:SHOP.TO").key == "bars:SHOP.TO:1D"
    with pytest.raises(ValueError):
        Topic.parse("bars:local:file.csv")


def test_bar_subscription_polls_again_and_keeps_historical_quality(tmp_path):
    async def run():
        calls = []

        class Gateway:
            config = replace(Config(tmp_path), stream_poll=0.02, ttl=0.02)

            def bars(self, **params):
                calls.append(params)
                return {"ok": True, "data": {"AAPL.US": [{"close": 100}]}, "gateway": {}}

        hub = StreamHub(Gateway())
        listener = hub.subscribe([Topic.parse("bars:AAPL.US:1m")])
        first = (await asyncio.wait_for(listener.take(), 1))[0]
        second = (await asyncio.wait_for(listener.take(), 1))[0]
        assert len(calls) >= 2 and calls[0]["interval"] == "1m"
        assert first["payload"]["gateway"]["quality"] == "historical_bars"
        assert second["id"] > first["id"]
        await hub.close()

    asyncio.run(run())


def test_repeated_subscribe_cancel_releases_channel_state(tmp_path):
    async def run():
        class Gateway:
            config = Config(tmp_path)

            def bars(self, **params):
                return {"ok": True, "data": {"AAPL.US": [{"close": 100}]}, "gateway": {}}

        hub = StreamHub(Gateway())
        for _ in range(20):
            listener = hub.subscribe([Topic.parse("bars:AAPL.US:1m")])
            await asyncio.wait_for(listener.take(), 1)
            await hub.unsubscribe(listener)
        assert hub.status()["clients"] == hub.status()["pending_updates"] == 0
        assert not hub.channels
        await hub.close()

    asyncio.run(run())


def test_connection_logging_does_not_retain_the_connection_after_close():
    import gc
    import weakref
    from websockets.client import ClientProtocol
    from websockets.uri import parse_uri
    from src.data_gateway.streams import _public_connection
    from src.data_gateway.transport import tls_context
    import ssl

    async def run():
        enabled = gc.isenabled()
        gc.disable()
        try:
            protocol = ClientProtocol(parse_uri("wss://example.org"))
            connection = _public_connection(protocol, ping_interval=None)
            reference = weakref.ref(connection)
            assert connection.keepalive_task is None
            assert connection.logger.extra == {"websocket_id": str(connection.id)}
            del connection
            assert reference() is None  # Would fail with the SDK's self-referencing adapter.
        finally:
            if enabled:
                gc.enable()

    asyncio.run(run())
    context = tls_context()
    assert tls_context() is context
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_aborted_real_socket_releases_connection_without_cyclic_gc():
    import gc
    import weakref
    from websockets.asyncio.server import serve
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed
    from src.data_gateway.websocket import PublicConnection

    async def abort(connection):
        await connection.recv()
        connection.transport.abort()

    async def run():
        enabled = gc.isenabled()
        gc.disable()
        try:
            async with serve(abort, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                for _ in range(5):
                    async with connect(
                        f"ws://127.0.0.1:{port}",
                        create_connection=PublicConnection,
                        ping_interval=None,
                        compression=None,
                    ) as connection:
                        reference = weakref.ref(connection)
                        await connection.send("abort")
                        try:
                            await connection.recv()
                        except ConnectionClosed:
                            pass
                    del connection
                    await asyncio.sleep(0)
                    assert reference() is None
        finally:
            if enabled:
                gc.enable()

    asyncio.run(run())
