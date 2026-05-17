import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.config import Settings
from src.market_data import OhlcvBar
from src.order_executor import OrderResult, OrderStatus
from src.realtime_quotes import QuoteStore, RealtimeQuote
from src.web_app import DashboardState, create_app, read_trade_records


def _settings(*, dry_run: bool = True, realtime_quotes_enabled: bool = False) -> Settings:
    return Settings(
        dry_run=dry_run,
        base_url="https://openapi.koreainvestment.com:9443",
        kis_app_key="app-key",
        kis_app_secret="secret",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
        realtime_quotes_enabled=realtime_quotes_enabled,
        kis_ws_base_url="ws://ops.koreainvestment.com:21000",
    )


class FakeTradingCycle:
    def __init__(self, result: OrderResult | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0

    def run_once(self, *, now: datetime):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return [] if self.result is None else [self.result]


class FailingMarketDataClient:
    def __init__(self) -> None:
        self.price_calls: list[str] = []
        self.ohlcv_calls: list[tuple[str, object, object]] = []

    def get_price(self, symbol: str):
        self.price_calls.append(symbol)
        raise AssertionError("watchlist must not call REST price endpoint")

    def get_daily_ohlcv(self, symbol, start_date, end_date):
        self.ohlcv_calls.append((symbol, start_date, end_date))
        return [
            OhlcvBar(symbol=symbol, trade_date=end_date, open=49_000, high=51_000, low=48_500, close=50_000, volume=1000)
        ]


def _state(tmp_path: Path, *, settings: Settings | None = None, quote_store: QuoteStore | None = None) -> DashboardState:
    return DashboardState(
        settings=settings or _settings(),
        token_cache_path=tmp_path / "token.json",
        trade_log_path=tmp_path / "trades.jsonl",
        quote_store=quote_store or QuoteStore(),
    )


def test_status_hides_sensitive_values_and_reports_realtime_state(tmp_path: Path) -> None:
    token_cache = tmp_path / "kis_token_cache.json"
    token_cache.write_text("{}", encoding="utf-8")
    state = _state(tmp_path, settings=_settings(realtime_quotes_enabled=True))
    state.token_cache_path = token_cache
    state.realtime_connected = True
    state.realtime_last_message_at = "2026-05-16T09:01:00"
    client = TestClient(create_app(state=state))

    response = client.get("/api/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["dry_run"] is True
    assert payload["base_url_type"] == "real"
    assert payload["token_cache_exists"] is True
    assert payload["realtime_quotes_enabled"] is True
    assert payload["realtime_connected"] is True
    assert payload["realtime_last_error"] is None
    assert payload["realtime_last_message_at"] == "2026-05-16T09:01:00"
    serialized = json.dumps(payload)
    assert "12345678" not in serialized
    assert "secret" not in serialized
    assert "app-key" not in serialized


def test_dashboard_html_contains_realtime_quote_controls(tmp_path: Path) -> None:
    client = TestClient(create_app(state=_state(tmp_path)))

    response = client.get("/")

    assert response.status_code == 200
    html = response.text
    assert "봇 상태" in html
    assert "계좌" in html
    assert "보유종목" in html
    assert "관심종목" in html
    assert "실시간 시세" in html
    assert "/ws/quotes" in html
    assert "connectQuoteSocket" in html


def test_trades_endpoint_returns_latest_records_and_skips_bad_json(tmp_path: Path) -> None:
    trade_log = tmp_path / "trades.jsonl"
    trade_log.write_text(
        "\n".join(
            [
                '{"symbol":"OLD","status":"FILLED","submitted_at":"2026-05-15T09:00:00"}',
                "not json",
                '{"symbol":"NEW","status":"REJECTED","submitted_at":"2026-05-15T10:00:00"}',
            ]
        ),
        encoding="utf-8",
    )
    state = _state(tmp_path)
    state.trade_log_path = trade_log
    client = TestClient(create_app(state=state))

    response = client.get("/api/trades")

    assert response.status_code == 200
    assert [record["symbol"] for record in response.json()["records"]] == ["NEW", "OLD"]
    assert len(read_trade_records(trade_log)) == 2


def test_run_once_rejects_when_dry_run_is_disabled(tmp_path: Path) -> None:
    state = _state(tmp_path, settings=_settings(dry_run=False))
    client = TestClient(create_app(state=state, trading_cycle_factory=lambda: FakeTradingCycle()))

    response = client.post("/api/dry-run/run-once")

    assert response.status_code == 403
    assert "DRY_RUN" in response.json()["detail"]


def test_run_once_returns_order_results_when_dry_run_enabled(tmp_path: Path) -> None:
    result = OrderResult(
        symbol="069500",
        side="BUY",
        status=OrderStatus.FILLED,
        requested_quantity=2,
        filled_quantity=2,
        price=50_000,
        dry_run=True,
        reasons=("dry run simulated fill",),
        submitted_at=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc),
    )
    cycle = FakeTradingCycle(result=result)
    client = TestClient(create_app(state=_state(tmp_path), trading_cycle_factory=lambda: cycle))

    response = client.post("/api/dry-run/run-once")

    assert response.status_code == 200
    assert response.json()["orders"][0]["symbol"] == "069500"
    assert cycle.calls == 1


def test_auto_start_is_idempotent_and_requires_dry_run(tmp_path: Path) -> None:
    disabled_client = TestClient(
        create_app(state=_state(tmp_path, settings=_settings(dry_run=False)), trading_cycle_factory=lambda: FakeTradingCycle())
    )
    assert disabled_client.post("/api/dry-run/auto/start").status_code == 403

    enabled_client = TestClient(create_app(state=_state(tmp_path), trading_cycle_factory=lambda: FakeTradingCycle()))
    first = enabled_client.post("/api/dry-run/auto/start")
    second = enabled_client.post("/api/dry-run/auto/start")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["auto_running"] is True
    assert second.json()["message"] == "already running"


def test_auto_start_requires_realtime_connection_when_enabled(tmp_path: Path) -> None:
    state = _state(tmp_path, settings=_settings(realtime_quotes_enabled=True))
    state.realtime_connected = False
    state.realtime_last_error = "websocket failed"
    client = TestClient(create_app(state=state, trading_cycle_factory=lambda: FakeTradingCycle()))

    response = client.post("/api/dry-run/auto/start")

    assert response.status_code == 503
    assert "realtime quotes are not connected" in response.json()["detail"]
    assert state.auto_running is False


def test_auto_iteration_stops_with_error(tmp_path: Path) -> None:
    state = _state(tmp_path)
    app = create_app(state=state, trading_cycle_factory=lambda: FakeTradingCycle(error=RuntimeError("api failed")))
    client = TestClient(app)

    client.post("/api/dry-run/auto/start")
    with pytest.raises(RuntimeError):
        state.run_auto_iteration()

    assert state.auto_running is False
    assert state.auto_status == "stopped_with_error"
    assert "api failed" in state.last_error


def test_auto_stop_clears_previous_error_state(tmp_path: Path) -> None:
    state = _state(tmp_path)
    state.auto_status = "stopped_with_error"
    state.last_error = "previous API failure"
    client = TestClient(create_app(state=state, trading_cycle_factory=lambda: FakeTradingCycle()))

    response = client.post("/api/dry-run/auto/stop")

    assert response.status_code == 200
    payload = client.get("/api/status").json()
    assert payload["auto_status"] == "stopped"
    assert payload["last_error"] is None


def test_watchlist_returns_quote_store_values_without_rest_price_call(tmp_path: Path) -> None:
    quote_store = QuoteStore()
    quote_store.update(RealtimeQuote("069500", 117_200, -7_655, 30_488_390, datetime(2026, 5, 16, 9, 1), "kis_ws"))
    market_data = FailingMarketDataClient()
    client = TestClient(create_app(state=_state(tmp_path, quote_store=quote_store), market_data_factory=lambda: market_data))

    response = client.get("/api/watchlist")

    assert response.status_code == 200
    assert response.json()["items"] == [
        {
            "symbol": "069500",
            "name": "KODEX 200",
            "price": 117_200,
            "change": -7_655,
            "volume": 30_488_390,
            "received_at": "2026-05-16T09:01:00",
            "source": "kis_ws",
            "status": "realtime",
        }
    ]
    assert market_data.price_calls == []


def test_watchlist_returns_waiting_state_before_first_realtime_quote(tmp_path: Path) -> None:
    client = TestClient(create_app(state=_state(tmp_path), market_data_factory=lambda: FailingMarketDataClient()))

    response = client.get("/api/watchlist")

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "waiting"
    assert response.json()["items"][0]["price"] is None
    assert response.json()["items"][0]["message"] == "실시간 수신 대기중"


def test_realtime_quotes_snapshot_endpoint(tmp_path: Path) -> None:
    quote_store = QuoteStore()
    quote_store.update(RealtimeQuote("069500", 117_200, -7_655, 30_488_390, datetime(2026, 5, 16, 9, 1), "kis_ws"))
    client = TestClient(create_app(state=_state(tmp_path, quote_store=quote_store)))

    response = client.get("/api/realtime/quotes")

    assert response.status_code == 200
    assert response.json()["quotes"][0]["symbol"] == "069500"
    assert response.json()["quotes"][0]["price"] == 117_200


def test_dashboard_quotes_websocket_sends_initial_and_updated_quotes(tmp_path: Path) -> None:
    quote_store = QuoteStore()
    quote_store.update(RealtimeQuote("069500", 117_200, -7_655, 30_488_390, datetime(2026, 5, 16, 9, 1), "kis_ws"))
    client = TestClient(create_app(state=_state(tmp_path, quote_store=quote_store)))

    with client.websocket_connect("/ws/quotes") as websocket:
        initial = websocket.receive_json()
        assert initial["type"] == "snapshot"
        assert initial["quotes"][0]["price"] == 117_200

        quote_store.update(RealtimeQuote("069500", 117_500, -7_355, 30_500_000, datetime(2026, 5, 16, 9, 2), "kis_ws"))
        update = websocket.receive_json()

    assert update["type"] == "quote"
    assert update["quote"]["price"] == 117_500


def test_watchlist_chart_uses_previous_weekday_for_weekend_end_date(tmp_path: Path) -> None:
    market_data = FailingMarketDataClient()
    client = TestClient(
        create_app(
            state=_state(tmp_path),
            market_data_factory=lambda: market_data,
            today=lambda: datetime(2026, 5, 16),
        )
    )

    response = client.get("/api/watchlist/069500/ohlcv")

    assert response.status_code == 200
    assert response.json()["bars"][0]["close"] == 50_000
    assert market_data.ohlcv_calls[0][2].isoformat() == "2026-05-15"
