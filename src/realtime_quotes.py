from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Protocol

from src.config import Settings
from src.kis_auth import KisAuthClient


KIS_REALTIME_PRICE_TR_ID = "H0STCNT0"


@dataclass(frozen=True)
class RealtimeQuote:
    symbol: str
    price: int
    change: int
    volume: int
    received_at: datetime
    source: str


class WebSocketLike(Protocol):
    async def send(self, data: str) -> None:
        ...

    async def close(self) -> None:
        ...


class QuoteStore:
    def __init__(self) -> None:
        self._quotes: dict[str, RealtimeQuote] = {}
        self._subscribers: set[asyncio.Queue[RealtimeQuote]] = set()

    def update(self, quote: RealtimeQuote) -> None:
        self._quotes[quote.symbol] = quote
        for queue in list(self._subscribers):
            queue.put_nowait(quote)

    def get(self, symbol: str) -> dict[str, Any] | None:
        quote = self._quotes.get(symbol)
        return None if quote is None else _quote_to_dict(quote)

    def snapshot(self) -> list[dict[str, Any]]:
        return [_quote_to_dict(self._quotes[symbol]) for symbol in sorted(self._quotes)]

    def subscribe(self) -> asyncio.Queue[RealtimeQuote]:
        queue: asyncio.Queue[RealtimeQuote] = asyncio.Queue()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[RealtimeQuote]) -> None:
        self._subscribers.discard(queue)


class KisRealtimeQuoteClient:
    def __init__(
        self,
        settings: Settings,
        auth_client: KisAuthClient,
        quote_store: QuoteStore,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.auth_client = auth_client
        self.quote_store = quote_store
        self.logger = logger or logging.getLogger("ai_financial")
        self.connected = False
        self.running = False
        self.last_error: str | None = None
        self.last_message_at: str | None = None
        self._websocket: WebSocketLike | None = None

    @staticmethod
    def subscription_message(approval_key: str, symbol: str) -> dict[str, Any]:
        return {
            "header": {
                "approval_key": approval_key,
                "custtype": "P",
                "tr_type": "1",
                "content-type": "utf-8",
            },
            "body": {"input": {"tr_id": KIS_REALTIME_PRICE_TR_ID, "tr_key": symbol}},
        }

    async def start(self) -> None:
        self.running = True
        self.last_error = None
        try:
            approval_key = self.auth_client.issue_websocket_approval_key()
            import websockets

            async with websockets.connect(self.settings.kis_ws_base_url) as websocket:
                self._websocket = websocket
                self.connected = True
                for symbol in self.settings.target_etfs:
                    await websocket.send(json.dumps(self.subscription_message(approval_key, symbol)))
                async for message in websocket:
                    if not self.running:
                        break
                    quote = parse_realtime_price_message(str(message))
                    if quote is None:
                        continue
                    self.last_message_at = quote.received_at.isoformat()
                    self.quote_store.update(quote)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            self.logger.error("kis_realtime_quote_failure", extra={"event": {"message": self.last_error}})
        finally:
            self.connected = False
            self.running = False
            self._websocket = None

    async def stop(self) -> None:
        self.running = False
        if self._websocket is not None:
            await self._websocket.close()


def parse_realtime_price_message(message: str) -> RealtimeQuote | None:
    if not message or message.lstrip().startswith("{"):
        return None
    parts = message.split("|", 3)
    if len(parts) != 4 or parts[1] != KIS_REALTIME_PRICE_TR_ID:
        return None
    fields = parts[3].split("^")
    if len(fields) <= 13:
        return None
    try:
        return RealtimeQuote(
            symbol=fields[0],
            price=_to_int(fields[2]),
            change=_to_int(fields[4]),
            volume=_to_int(fields[13]),
            received_at=datetime.now(),
            source="kis_ws",
        )
    except (TypeError, ValueError):
        return None


def _quote_to_dict(quote: RealtimeQuote) -> dict[str, Any]:
    data = asdict(quote)
    data["received_at"] = quote.received_at.isoformat()
    return data


def _to_int(value: Any) -> int:
    return int(float(str(value).replace(",", "").strip() or "0"))
