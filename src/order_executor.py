from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path

from src.config import Settings
from src.risk_manager import OrderRequest, PortfolioSnapshot, RiskManager, RiskPolicy
from src.trade_logger import TradeLogger


class OrderExecutionError(RuntimeError):
    """Raised when an order cannot be routed safely."""


class OrderStatus(str, Enum):
    FILLED = "FILLED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class OrderResult:
    symbol: str
    side: str
    status: OrderStatus
    requested_quantity: int
    filled_quantity: int
    price: int
    dry_run: bool
    reasons: tuple[str, ...]
    submitted_at: datetime


class DryRunOrderExecutor:
    def __init__(
        self,
        settings: Settings,
        *,
        risk_manager: RiskManager | None = None,
        log_path: str | Path = "logs/trades.jsonl",
    ) -> None:
        if not settings.dry_run:
            raise OrderExecutionError("Real trading is not implemented and cannot be enabled automatically")
        self.settings = settings
        self.risk_manager = risk_manager or RiskManager(RiskPolicy())
        self.trade_logger = TradeLogger(log_path)

    def submit_order(self, order: OrderRequest, portfolio: PortfolioSnapshot, *, now: datetime) -> OrderResult:
        decision = self.risk_manager.validate_order(order, portfolio, now=now)
        if not decision.approved:
            result = OrderResult(
                symbol=order.symbol,
                side=order.side.value,
                status=OrderStatus.REJECTED,
                requested_quantity=order.quantity,
                filled_quantity=0,
                price=order.price,
                dry_run=True,
                reasons=decision.reasons,
                submitted_at=now,
            )
            self.trade_logger.write(result)
            return result

        result = OrderResult(
            symbol=order.symbol,
            side=order.side.value,
            status=OrderStatus.FILLED,
            requested_quantity=order.quantity,
            filled_quantity=order.quantity,
            price=order.price,
            dry_run=True,
            reasons=("dry run simulated fill",),
            submitted_at=now,
        )
        self.trade_logger.write(result)
        return result
