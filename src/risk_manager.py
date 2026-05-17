from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from enum import Enum
from types import MappingProxyType
from typing import Mapping


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: OrderSide
    quantity: int
    price: int

    @property
    def amount(self) -> int:
        return self.quantity * self.price


@dataclass(frozen=True)
class PortfolioSnapshot:
    cash: int
    total_equity: int
    positions: Mapping[str, int]
    exposure_amount: int
    pending_buy_symbols: frozenset[str]
    daily_realized_pnl: int
    consecutive_losses: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", MappingProxyType(dict(self.positions)))


@dataclass(frozen=True)
class RiskPolicy:
    max_position_ratio: float = 0.05
    max_positions: int = 3
    max_total_exposure_ratio: float = 0.30
    max_daily_loss_ratio: float = 0.02
    max_consecutive_losses: int = 3
    buy_start: time = time(9, 5)
    buy_end: time = time(15, 10)


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reasons: tuple[str, ...]


class RiskManager:
    def __init__(self, policy: RiskPolicy) -> None:
        self.policy = policy

    def validate_order(self, order: OrderRequest, portfolio: PortfolioSnapshot, *, now: datetime) -> RiskDecision:
        reasons: list[str] = []
        if order.quantity <= 0:
            reasons.append("quantity must be positive")
        if order.price <= 0:
            reasons.append("price must be positive")

        if order.side == OrderSide.BUY:
            reasons.extend(self._validate_buy(order, portfolio, now))
        elif order.side == OrderSide.SELL:
            reasons.extend(self._validate_sell(order, portfolio))
        else:
            reasons.append("unsupported order side")

        if reasons:
            return RiskDecision(approved=False, reasons=tuple(reasons))
        return RiskDecision(approved=True, reasons=("approved",))

    def _validate_buy(self, order: OrderRequest, portfolio: PortfolioSnapshot, now: datetime) -> list[str]:
        reasons: list[str] = []
        current_time = now.time()
        if current_time < self.policy.buy_start:
            reasons.append("buy before 09:05")
        if current_time > self.policy.buy_end:
            reasons.append("buy after 15:10")
        if order.amount > portfolio.total_equity * self.policy.max_position_ratio:
            reasons.append("position size exceeds 5%")
        if order.amount > portfolio.cash:
            reasons.append("insufficient cash")
        held_quantity = portfolio.positions.get(order.symbol, 0)
        if held_quantity > 0:
            reasons.append("duplicate buy existing position")
        if order.symbol in portfolio.pending_buy_symbols:
            reasons.append("duplicate buy pending order")
        if self._position_count(portfolio) >= self.policy.max_positions and held_quantity <= 0:
            reasons.append("max 3 positions reached")
        if portfolio.exposure_amount + order.amount > portfolio.total_equity * self.policy.max_total_exposure_ratio:
            reasons.append("total exposure exceeds 30%")
        if portfolio.daily_realized_pnl <= -(portfolio.total_equity * self.policy.max_daily_loss_ratio):
            reasons.append("daily loss exceeds 2%")
        if portfolio.consecutive_losses >= self.policy.max_consecutive_losses:
            reasons.append("3 consecutive losses")
        return reasons

    def _validate_sell(self, order: OrderRequest, portfolio: PortfolioSnapshot) -> list[str]:
        held_quantity = portfolio.positions.get(order.symbol, 0)
        if held_quantity < order.quantity:
            return ["insufficient held quantity"]
        return []

    def _position_count(self, portfolio: PortfolioSnapshot) -> int:
        return sum(1 for quantity in portfolio.positions.values() if quantity > 0)
