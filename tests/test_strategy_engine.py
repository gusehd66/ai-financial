from datetime import date, timedelta

from src.market_data import OhlcvBar
from src.strategy_engine import SignalAction, StrategyEngine


def _bars(closes: list[int], volumes: list[int] | None = None) -> list[OhlcvBar]:
    if volumes is None:
        volumes = [1000 + index for index in range(len(closes))]
    start = date(2026, 1, 1)
    return [
        OhlcvBar(
            symbol="069500",
            trade_date=start + timedelta(days=index),
            open=close - 10,
            high=close + 20,
            low=close - 20,
            close=close,
            volume=volumes[index],
        )
        for index, close in enumerate(closes)
    ]


def test_moving_average_uses_latest_window() -> None:
    engine = StrategyEngine()

    assert engine.moving_average([10, 20, 30, 40, 50], 3) == 40.0


def test_rsi_returns_middle_value_for_balanced_changes() -> None:
    engine = StrategyEngine()
    values = [100, 102, 101, 103, 102, 104, 103, 105]

    rsi = engine.rsi(values, period=6)

    assert 55.0 <= rsi <= 70.0


def test_buy_signal_requires_ma_rsi_gap_and_volume_rules() -> None:
    engine = StrategyEngine()
    bars = _bars(
        [100, 101, 102, 103, 104, 105, 104, 105, 104, 105, 106, 105, 106, 105, 106, 107, 106, 107, 106, 107],
        [1000] * 19 + [1600],
    )

    signal = engine.evaluate_entry("069500", bars)

    assert signal.action == SignalAction.BUY
    assert signal.symbol == "069500"
    assert "5MA > 20MA" in signal.reasons
    assert "RSI between 40 and 65" in signal.reasons
    assert "volume increased" in signal.reasons


def test_buy_signal_holds_on_excessive_gap_up() -> None:
    engine = StrategyEngine()
    bars = _bars(
        [100, 101, 102, 103, 104, 105, 104, 105, 104, 105, 106, 105, 106, 105, 106, 107, 106, 107, 106, 107],
        [1000] * 19 + [1600],
    )
    last = bars[-1]
    bars[-1] = OhlcvBar(
        symbol=last.symbol,
        trade_date=last.trade_date,
        open=120,
        high=122,
        low=119,
        close=121,
        volume=last.volume,
    )

    signal = engine.evaluate_entry("069500", bars)

    assert signal.action == SignalAction.HOLD
    assert "excessive gap-up" in signal.reasons


def test_exit_signal_triggers_take_profit_and_stop_loss() -> None:
    engine = StrategyEngine()

    take_profit = engine.evaluate_exit("069500", entry_price=10000, current_price=10250)
    stop_loss = engine.evaluate_exit("069500", entry_price=10000, current_price=9850)

    assert take_profit.action == SignalAction.SELL
    assert "take profit" in take_profit.reasons
    assert stop_loss.action == SignalAction.SELL
    assert "stop loss" in stop_loss.reasons
