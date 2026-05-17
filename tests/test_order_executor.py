import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.config import Settings
from src.order_executor import DryRunOrderExecutor, OrderExecutionError, OrderStatus
from src.risk_manager import OrderRequest, OrderSide, PortfolioSnapshot


def _settings(dry_run: bool = True) -> Settings:
    return Settings(
        dry_run=dry_run,
        base_url="https://openapivts.koreainvestment.com:29443",
        kis_app_key="app-key",
        kis_app_secret="secret",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
    )


def _portfolio() -> PortfolioSnapshot:
    return PortfolioSnapshot(
        cash=1_000_000,
        total_equity=2_000_000,
        positions={},
        exposure_amount=0,
        pending_buy_symbols=frozenset(),
        daily_realized_pnl=0,
        consecutive_losses=0,
    )


def test_dry_run_executor_records_fake_fill_after_risk_approval(tmp_path: Path) -> None:
    executor = DryRunOrderExecutor(_settings(), log_path=tmp_path / "trades.jsonl")
    order = OrderRequest(symbol="069500", side=OrderSide.BUY, quantity=2, price=50_000)

    result = executor.submit_order(order, _portfolio(), now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert result.status == OrderStatus.FILLED
    assert result.dry_run is True
    assert result.filled_quantity == 2
    record = json.loads((tmp_path / "trades.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert record["symbol"] == "069500"
    assert record["status"] == "FILLED"
    assert record["dry_run"] is True


def test_dry_run_executor_rejects_when_risk_manager_rejects(tmp_path: Path) -> None:
    executor = DryRunOrderExecutor(_settings(), log_path=tmp_path / "trades.jsonl")
    order = OrderRequest(symbol="069500", side=OrderSide.BUY, quantity=3, price=50_000)

    result = executor.submit_order(order, _portfolio(), now=datetime(2026, 5, 15, 9, 30, tzinfo=timezone.utc))

    assert result.status == OrderStatus.REJECTED
    assert "position size exceeds 5%" in result.reasons
    assert (tmp_path / "trades.jsonl").exists()


def test_executor_refuses_to_run_when_dry_run_is_disabled() -> None:
    with pytest.raises(OrderExecutionError, match="Real trading is not implemented"):
        DryRunOrderExecutor(_settings(dry_run=False))
