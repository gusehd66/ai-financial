from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from src.config import Settings
from src.kis_auth import AccountBalance
from src.market_data import OhlcvBar, PriceQuote
from src.order_executor import DryRunOrderExecutor, OrderResult
from src.portfolio_manager import PortfolioManager
from src.risk_manager import OrderRequest, OrderSide, PortfolioSnapshot, RiskPolicy
from src.strategy_engine import SignalAction, StrategyEngine


class BalanceClient(Protocol):
    def get_balance(self) -> AccountBalance:
        ...


class MarketDataProvider(Protocol):
    def get_price(self, symbol: str) -> PriceQuote:
        ...

    def get_daily_ohlcv(self, symbol: str, start_date: date, end_date: date) -> list[OhlcvBar]:
        ...


class DryRunTradingCycle:
    def __init__(
        self,
        settings: Settings,
        *,
        auth_client: BalanceClient,
        market_data_client: MarketDataProvider,
        strategy_engine: StrategyEngine | None = None,
        portfolio_manager: PortfolioManager | None = None,
        trade_log_path: str | Path = "logs/trades.jsonl",
        history_days: int = 40,
    ) -> None:
        self.settings = settings
        self.auth_client = auth_client
        self.market_data_client = market_data_client
        self.strategy_engine = strategy_engine or StrategyEngine()
        self.portfolio_manager = portfolio_manager or PortfolioManager()
        self.order_executor = DryRunOrderExecutor(settings, log_path=trade_log_path)
        self.history_days = history_days

    def run_once(self, *, now: datetime) -> list[OrderResult]:
        balance = self.auth_client.get_balance()
        held_quotes = self._fetch_held_quotes(balance)
        portfolio = self.portfolio_manager.build_snapshot(balance, held_quotes)
        results: list[OrderResult] = []

        for symbol in self.settings.target_etfs:
            if portfolio.positions.get(symbol, 0) > 0:
                continue
            end_date = _last_weekday(now.date())
            start_date = end_date - timedelta(days=self.history_days)
            bars = self.market_data_client.get_daily_ohlcv(symbol, start_date, end_date)
            signal = self.strategy_engine.evaluate_entry(symbol, bars)
            if signal.action != SignalAction.BUY:
                continue
            quote = self.market_data_client.get_price(symbol)
            quantity = self._calculate_buy_quantity(portfolio, quote.price)
            if quantity <= 0:
                continue
            order = OrderRequest(symbol=symbol, side=OrderSide.BUY, quantity=quantity, price=quote.price)
            result = self.order_executor.submit_order(order, portfolio, now=now)
            results.append(result)
            portfolio = self._mark_pending(portfolio, symbol)

        return results

    def _fetch_held_quotes(self, balance: AccountBalance) -> dict[str, PriceQuote]:
        quotes: dict[str, PriceQuote] = {}
        for position in balance.positions:
            if position.quantity > 0:
                quotes[position.symbol] = self.market_data_client.get_price(position.symbol)
        return quotes

    def _calculate_buy_quantity(self, portfolio: PortfolioSnapshot, price: int) -> int:
        if price <= 0:
            return 0
        max_amount = int(portfolio.total_equity * RiskPolicy().max_position_ratio)
        available_amount = min(max_amount, portfolio.cash)
        return available_amount // price

    def _mark_pending(self, portfolio: PortfolioSnapshot, symbol: str) -> PortfolioSnapshot:
        return PortfolioSnapshot(
            cash=portfolio.cash,
            total_equity=portfolio.total_equity,
            positions=portfolio.positions,
            exposure_amount=portfolio.exposure_amount,
            pending_buy_symbols=frozenset((*portfolio.pending_buy_symbols, symbol)),
            daily_realized_pnl=portfolio.daily_realized_pnl,
            consecutive_losses=portfolio.consecutive_losses,
        )


def _last_weekday(value: date) -> date:
    while value.weekday() >= 5:
        value -= timedelta(days=1)
    return value
