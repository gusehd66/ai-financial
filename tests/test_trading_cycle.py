from datetime import date, datetime, timedelta, timezone

from src.config import Settings
from src.kis_auth import AccountBalance
from src.market_data import OhlcvBar, PriceQuote
from src.order_executor import OrderStatus
from src.trading_cycle import DryRunTradingCycle


class FakeAuthClient:
    def get_balance(self) -> AccountBalance:
        return AccountBalance(cash=2_000_000, total_evaluation_amount=2_000_000, positions=())


class FakeMarketDataClient:
    def __init__(self, closes: list[int], price: int = 50_000) -> None:
        self.closes = closes
        self.price = price
        self.price_calls: list[str] = []
        self.ohlcv_calls: list[str] = []
        self.ohlcv_ranges: list[tuple[date, date]] = []

    def get_price(self, symbol: str) -> PriceQuote:
        self.price_calls.append(symbol)
        return PriceQuote(symbol=symbol, price=self.price, change=0, volume=2000)

    def get_daily_ohlcv(self, symbol: str, start_date: date, end_date: date) -> list[OhlcvBar]:
        self.ohlcv_calls.append(symbol)
        self.ohlcv_ranges.append((start_date, end_date))
        start = end_date - timedelta(days=len(self.closes) - 1)
        return [
            OhlcvBar(
                symbol=symbol,
                trade_date=start + timedelta(days=index),
                open=close,
                high=close + 10,
                low=close - 10,
                close=close,
                volume=1000 if index < len(self.closes) - 1 else 1600,
            )
            for index, close in enumerate(self.closes)
        ]


def _settings() -> Settings:
    return Settings(
        dry_run=True,
        base_url="https://openapivts.koreainvestment.com:29443",
        kis_app_key="app-key",
        kis_app_secret="secret",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
    )


def test_run_once_submits_dry_run_order_for_buy_signal(tmp_path) -> None:
    closes = [100, 101, 102, 103, 104, 105, 104, 105, 104, 105, 106, 105, 106, 105, 106, 107, 106, 107, 106, 107]
    cycle = DryRunTradingCycle(
        _settings(),
        auth_client=FakeAuthClient(),
        market_data_client=FakeMarketDataClient(closes),
        trade_log_path=tmp_path / "trades.jsonl",
    )

    results = cycle.run_once(now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert len(results) == 1
    assert results[0].status == OrderStatus.FILLED
    assert results[0].requested_quantity == 2
    assert results[0].price == 50_000


def test_run_once_does_not_submit_order_for_hold_signal(tmp_path) -> None:
    closes = [120, 119, 118, 117, 116, 115, 114, 113, 112, 111, 110, 109, 108, 107, 106, 105, 104, 103, 102, 101]
    cycle = DryRunTradingCycle(
        _settings(),
        auth_client=FakeAuthClient(),
        market_data_client=FakeMarketDataClient(closes),
        trade_log_path=tmp_path / "trades.jsonl",
    )

    results = cycle.run_once(now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert results == []


def test_run_once_uses_previous_weekday_for_weekend_market_data(tmp_path) -> None:
    closes = [100, 101, 102, 103, 104, 105, 104, 105, 104, 105, 106, 105, 106, 105, 106, 107, 106, 107, 106, 107]
    market_data = FakeMarketDataClient(closes)
    cycle = DryRunTradingCycle(
        _settings(),
        auth_client=FakeAuthClient(),
        market_data_client=market_data,
        trade_log_path=tmp_path / "trades.jsonl",
    )

    cycle.run_once(now=datetime(2026, 5, 16, 9, 30, tzinfo=timezone.utc))

    assert market_data.ohlcv_calls == ["069500"]
    assert market_data.ohlcv_ranges[0][1] == date(2026, 5, 15)
