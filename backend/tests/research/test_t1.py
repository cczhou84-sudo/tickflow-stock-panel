"""A 股回测当天买入不能当天卖出。不改撮合实现、只锁住现有结果。"""
from datetime import date, timedelta

import polars as pl

from app.backtest.engine import BacktestEngine, MatcherConfig
from app.research.backtest_batch import assert_no_same_day_round_trip, run_holdout_backtest
from app.research.common import as_date


def _rows(days: int = 4) -> pl.DataFrame:
    start = date(2024, 1, 2)
    rows = []
    for index in range(days):
        rows.append({
            "symbol": "600000.SH",
            "name": "浦发银行",
            "date": start + timedelta(days=index),
            "open": 10.0,
            "high": 10.2,
            "low": 9.8,
            "close": 10.0 + index * 0.1,
            "volume": 100_000,
            "score": 1.0,
            "signal_limit_up": False,
            "signal_limit_down": False,
        })
    return pl.DataFrame(rows)


def _mask(panel: pl.DataFrame, marks: set[tuple[str, int]]) -> pl.Series:
    base = date(2024, 1, 2)
    values = []
    for row in panel.select(["symbol", "date"]).iter_rows(named=True):
        day = (as_date(row["date"]) - base).days
        values.append((row["symbol"], day) in marks)
    return pl.Series(values)


def test_simulate_close_t_cannot_sell_on_the_entry_day():
    """单标的 close_t: 买入当根不检查离场, 次日卖出信号可以成交。

    open_t+1 的位移赋值在现有 simulate 里会因掩码长度报错, 不在本阶段改这段实现。
    两种成交口径的 T+1 由组合撮合覆盖。
    """
    panel = _rows()
    entries = _mask(panel, {("600000.SH", 0)})
    exits = _mask(panel, {("600000.SH", 0), ("600000.SH", 1)})
    result = BacktestEngine(repo=None).simulate(
        panel,
        entries,
        exits,
        MatcherConfig(matching="close_t", fees_pct=0, slippage_bps=0),
    )
    assert_no_same_day_round_trip(result.trades)
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert as_date(trade.entry_date) == date(2024, 1, 2)
    assert as_date(trade.exit_date) == date(2024, 1, 3)


def test_portfolio_cannot_sell_on_the_entry_day():
    panel = _rows()
    entries = _mask(panel, {("600000.SH", 0)})
    exits = _mask(panel, {("600000.SH", 0), ("600000.SH", 1)})
    engine = BacktestEngine(repo=None)
    for fill in ("close_t", "open_t+1"):
        result = engine.simulate_portfolio(
            panel,
            entries,
            exits,
            MatcherConfig(
                matching=fill,
                fees_pct=0,
                slippage_bps=0,
                max_positions=1,
                initial_capital=100_000,
            ),
        )
        assert_no_same_day_round_trip(result.trades)


def test_holdout_batch_records_oos_and_rejects_same_day_round_trip():
    panel = _rows()
    entries = [True, False, False, False]
    exits = [True, True, False, False]
    outcome = run_holdout_backtest(panel, entries, exits, strategy_id="alpha", fill="close_t")
    assert outcome.completed is True
    assert outcome.has_oos is True
    assert outcome.same_day_sells == 0
    assert outcome.oos_start
    assert outcome.oos_end
    assert outcome.oos_start <= outcome.oos_end
    for trade in outcome.trades:
        assert trade["entry_date"] != trade["exit_date"]
