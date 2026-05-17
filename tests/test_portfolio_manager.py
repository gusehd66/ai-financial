import pytest

from src.kis_auth import AccountBalance, KisApiError, Position
from src.market_data import PriceQuote
from src.portfolio_manager import PortfolioManager


def test_build_snapshot_uses_current_prices_for_exposure() -> None:
    manager = PortfolioManager()
    balance = AccountBalance(
        cash=1_500_000,
        total_evaluation_amount=2_000_000,
        positions=(
            Position(symbol="069500", quantity=2, average_price=35_000),
            Position(symbol="360750", quantity=3, average_price=20_000),
        ),
    )
    quotes = {
        "069500": PriceQuote(symbol="069500", price=36_000, change=0, volume=1000),
        "360750": PriceQuote(symbol="360750", price=21_000, change=0, volume=1000),
    }

    snapshot = manager.build_snapshot(balance, quotes, pending_buy_symbols={"379810"})

    assert snapshot.cash == 1_500_000
    assert snapshot.total_equity == 2_000_000
    assert snapshot.positions == {"069500": 2, "360750": 3}
    assert snapshot.exposure_amount == 135_000
    assert snapshot.pending_buy_symbols == frozenset({"379810"})
    assert snapshot.daily_realized_pnl == 0
    assert snapshot.consecutive_losses == 0


def test_build_snapshot_fails_when_position_price_is_missing() -> None:
    manager = PortfolioManager()
    balance = AccountBalance(
        cash=1_500_000,
        total_evaluation_amount=2_000_000,
        positions=(Position(symbol="069500", quantity=2, average_price=35_000),),
    )

    with pytest.raises(KisApiError, match="missing current price"):
        manager.build_snapshot(balance, latest_quotes={})
