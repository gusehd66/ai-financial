from datetime import datetime, timezone

from src.risk_manager import (
    OrderRequest,
    OrderSide,
    PortfolioSnapshot,
    RiskDecision,
    RiskManager,
    RiskPolicy,
)


def _portfolio() -> PortfolioSnapshot:
    return PortfolioSnapshot(
        cash=1_000_000,
        total_equity=2_000_000,
        positions={"069500": 0, "360750": 2},
        exposure_amount=200_000,
        pending_buy_symbols=frozenset(),
        daily_realized_pnl=0,
        consecutive_losses=0,
    )


def test_buy_is_approved_when_all_risk_rules_pass() -> None:
    manager = RiskManager(RiskPolicy())
    order = OrderRequest(symbol="069500", side=OrderSide.BUY, quantity=2, price=50_000)
    now = datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc)

    decision = manager.validate_order(order, _portfolio(), now=now)

    assert decision == RiskDecision(approved=True, reasons=("approved",))


def test_buy_rejects_position_size_above_five_percent() -> None:
    manager = RiskManager(RiskPolicy())
    order = OrderRequest(symbol="069500", side=OrderSide.BUY, quantity=3, price=50_000)

    decision = manager.validate_order(order, _portfolio(), now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert decision.approved is False
    assert "position size exceeds 5%" in decision.reasons


def test_buy_rejects_duplicate_existing_position_and_pending_buy() -> None:
    manager = RiskManager(RiskPolicy())
    order = OrderRequest(symbol="360750", side=OrderSide.BUY, quantity=1, price=50_000)
    portfolio = _portfolio()

    decision = manager.validate_order(order, portfolio, now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert decision.approved is False
    assert "duplicate buy existing position" in decision.reasons


def test_buy_rejects_outside_trading_window() -> None:
    manager = RiskManager(RiskPolicy())
    order = OrderRequest(symbol="069500", side=OrderSide.BUY, quantity=1, price=50_000)

    early = manager.validate_order(order, _portfolio(), now=datetime(2026, 5, 15, 8, 59, tzinfo=timezone.utc))
    late = manager.validate_order(order, _portfolio(), now=datetime(2026, 5, 15, 15, 11, tzinfo=timezone.utc))

    assert "buy before 09:05" in early.reasons
    assert "buy after 15:10" in late.reasons


def test_buy_rejects_daily_loss_and_consecutive_losses() -> None:
    manager = RiskManager(RiskPolicy())
    order = OrderRequest(symbol="069500", side=OrderSide.BUY, quantity=1, price=50_000)
    portfolio = PortfolioSnapshot(
        cash=1_000_000,
        total_equity=2_000_000,
        positions={},
        exposure_amount=0,
        pending_buy_symbols=frozenset(),
        daily_realized_pnl=-40_000,
        consecutive_losses=3,
    )

    decision = manager.validate_order(order, portfolio, now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert decision.approved is False
    assert "daily loss exceeds 2%" in decision.reasons
    assert "3 consecutive losses" in decision.reasons


def test_sell_requires_held_quantity() -> None:
    manager = RiskManager(RiskPolicy())
    order = OrderRequest(symbol="069500", side=OrderSide.SELL, quantity=1, price=50_000)

    decision = manager.validate_order(order, _portfolio(), now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert decision.approved is False
    assert "insufficient held quantity" in decision.reasons
