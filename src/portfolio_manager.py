from __future__ import annotations

from collections.abc import Mapping, Iterable

from src.kis_auth import AccountBalance, KisApiError
from src.market_data import PriceQuote
from src.risk_manager import PortfolioSnapshot


class PortfolioManager:
    def build_snapshot(
        self,
        balance: AccountBalance,
        latest_quotes: Mapping[str, PriceQuote],
        *,
        pending_buy_symbols: Iterable[str] = (),
        daily_realized_pnl: int = 0,
        consecutive_losses: int = 0,
    ) -> PortfolioSnapshot:
        positions = {position.symbol: position.quantity for position in balance.positions if position.quantity > 0}
        exposure_amount = 0
        for symbol, quantity in positions.items():
            quote = latest_quotes.get(symbol)
            if quote is None:
                raise KisApiError(f"missing current price for held position: {symbol}")
            exposure_amount += quantity * quote.price

        return PortfolioSnapshot(
            cash=balance.cash,
            total_equity=balance.total_evaluation_amount,
            positions=positions,
            exposure_amount=exposure_amount,
            pending_buy_symbols=frozenset(pending_buy_symbols),
            daily_realized_pnl=daily_realized_pnl,
            consecutive_losses=consecutive_losses,
        )
