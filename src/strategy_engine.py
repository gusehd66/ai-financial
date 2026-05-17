from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.market_data import OhlcvBar


class SignalAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


@dataclass(frozen=True)
class TradeSignal:
    symbol: str
    action: SignalAction
    reasons: tuple[str, ...]


class StrategyEngine:
    def __init__(
        self,
        *,
        short_window: int = 5,
        long_window: int = 20,
        rsi_period: int = 14,
        min_rsi: float = 40.0,
        max_rsi: float = 65.0,
        max_gap_up: float = 0.03,
        take_profit: float = 0.025,
        stop_loss: float = -0.015,
    ) -> None:
        self.short_window = short_window
        self.long_window = long_window
        self.rsi_period = rsi_period
        self.min_rsi = min_rsi
        self.max_rsi = max_rsi
        self.max_gap_up = max_gap_up
        self.take_profit = take_profit
        self.stop_loss = stop_loss

    def moving_average(self, values: list[int] | list[float], window: int) -> float:
        if window <= 0:
            raise ValueError("window must be positive")
        if len(values) < window:
            raise ValueError("not enough values for moving average")
        return sum(values[-window:]) / window

    def rsi(self, values: list[int] | list[float], period: int | None = None) -> float:
        rsi_period = period or self.rsi_period
        if rsi_period <= 0:
            raise ValueError("period must be positive")
        if len(values) < rsi_period + 1:
            raise ValueError("not enough values for RSI")
        deltas = [values[index] - values[index - 1] for index in range(1, len(values))]
        recent = deltas[-rsi_period:]
        gains = [delta for delta in recent if delta > 0]
        losses = [-delta for delta in recent if delta < 0]
        average_gain = sum(gains) / rsi_period
        average_loss = sum(losses) / rsi_period
        if average_loss == 0:
            return 100.0
        relative_strength = average_gain / average_loss
        return 100.0 - (100.0 / (1.0 + relative_strength))

    def evaluate_entry(self, symbol: str, bars: list[OhlcvBar]) -> TradeSignal:
        if len(bars) < max(self.long_window, self.rsi_period + 1):
            return TradeSignal(symbol=symbol, action=SignalAction.HOLD, reasons=("not enough market data",))

        closes = [bar.close for bar in bars]
        short_ma = self.moving_average(closes, self.short_window)
        long_ma = self.moving_average(closes, self.long_window)
        latest_rsi = self.rsi(closes)
        last = bars[-1]
        previous = bars[-2]

        reasons: list[str] = []
        failures: list[str] = []
        if short_ma > long_ma:
            reasons.append("5MA > 20MA")
        else:
            failures.append("5MA <= 20MA")

        if self.min_rsi <= latest_rsi <= self.max_rsi:
            reasons.append("RSI between 40 and 65")
        else:
            failures.append("RSI outside 40-65")

        previous_close = max(previous.close, 1)
        gap = (last.open - previous_close) / previous_close
        if gap <= self.max_gap_up:
            reasons.append("no excessive gap-up")
        else:
            failures.append("excessive gap-up")

        if last.volume > previous.volume:
            reasons.append("volume increased")
        else:
            failures.append("volume not increased")

        if failures:
            return TradeSignal(symbol=symbol, action=SignalAction.HOLD, reasons=tuple(failures))
        return TradeSignal(symbol=symbol, action=SignalAction.BUY, reasons=tuple(reasons))

    def evaluate_exit(self, symbol: str, *, entry_price: int, current_price: int) -> TradeSignal:
        if entry_price <= 0:
            raise ValueError("entry_price must be positive")
        profit_ratio = (current_price - entry_price) / entry_price
        if profit_ratio >= self.take_profit:
            return TradeSignal(symbol=symbol, action=SignalAction.SELL, reasons=("take profit",))
        if profit_ratio <= self.stop_loss:
            return TradeSignal(symbol=symbol, action=SignalAction.SELL, reasons=("stop loss",))
        return TradeSignal(symbol=symbol, action=SignalAction.HOLD, reasons=("no exit rule matched",))
