from datetime import datetime

import pytest

from src.realtime_quotes import (
    KIS_REALTIME_PRICE_TR_ID,
    KisRealtimeQuoteClient,
    QuoteStore,
    RealtimeQuote,
    parse_realtime_price_message,
)


def test_parse_h0stcnt0_pipe_message_to_realtime_quote() -> None:
    fields = [
        "069500",
        "093001",
        "117200",
        "5",
        "-7655",
        "-6.13",
        "0",
        "116000",
        "118000",
        "115500",
        "117250",
        "117200",
        "10",
        "30488390",
    ]
    message = f"0|{KIS_REALTIME_PRICE_TR_ID}|001|{'^'.join(fields)}"

    quote = parse_realtime_price_message(message)

    assert quote is not None
    assert quote.symbol == "069500"
    assert quote.price == 117_200
    assert quote.change == -7_655
    assert quote.volume == 30_488_390
    assert quote.source == "kis_ws"


def test_parse_realtime_price_message_ignores_non_price_payloads() -> None:
    assert parse_realtime_price_message('{"header":{"tr_id":"PINGPONG"}}') is None
    assert parse_realtime_price_message("0|OTHER|001|069500^093001^117200") is None
    assert parse_realtime_price_message("bad") is None


def test_quote_store_keeps_latest_quote_per_symbol_and_snapshots_iso_time() -> None:
    store = QuoteStore()
    older = RealtimeQuote("069500", 100, 1, 10, datetime(2026, 5, 16, 9, 1), "test")
    newer = RealtimeQuote("069500", 110, 2, 20, datetime(2026, 5, 16, 9, 2), "test")

    store.update(older)
    store.update(newer)

    snapshot = store.snapshot()
    assert snapshot == [
        {
            "symbol": "069500",
            "price": 110,
            "change": 2,
            "volume": 20,
            "received_at": "2026-05-16T09:02:00",
            "source": "test",
        }
    ]


@pytest.mark.asyncio
async def test_quote_store_subscriber_receives_updates() -> None:
    store = QuoteStore()
    queue = store.subscribe()
    quote = RealtimeQuote("069500", 100, 1, 10, datetime(2026, 5, 16, 9, 1), "test")

    store.update(quote)

    assert await queue.get() == quote
    store.unsubscribe(queue)


def test_kis_realtime_subscription_message_uses_h0stcnt0() -> None:
    message = KisRealtimeQuoteClient.subscription_message("approval", "069500")

    assert message["header"]["approval_key"] == "approval"
    assert message["header"]["tr_type"] == "1"
    assert message["body"]["input"] == {"tr_id": "H0STCNT0", "tr_key": "069500"}
