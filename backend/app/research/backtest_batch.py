"""A 股回测批跑的持有窗口。

当天买入当天不能卖出由现有撮合循环保证、这里只验收、不改撮合实现。
按市场读取 t_plus 的改造留到后续、避免改变现有 A 股结果。整手仍由引擎按 100 股处理。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import polars as pl

from app.backtest.engine import BacktestEngine, MatcherConfig
from app.research.common import as_date


@dataclass
class BacktestOutcome:
    strategy_id: str
    completed: bool
    has_oos: bool
    trades: list[dict] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    error: str | None = None
    same_day_sells: int = 0
    oos_start: str | None = None
    oos_end: str | None = None
    oos_method: str = "holdout_window"
    fill: str = "open_t+1"

    def to_dict(self) -> dict:
        return {
            "strategy_id": self.strategy_id,
            "completed": self.completed,
            "has_oos": self.has_oos,
            "trades": self.trades,
            "metrics": self.metrics,
            "error": self.error,
            "same_day_sells": self.same_day_sells,
            "oos_start": self.oos_start,
            "oos_end": self.oos_end,
            "oos_method": self.oos_method,
            "fill": self.fill,
        }


def run_holdout_backtest(
    panel: pl.DataFrame,
    entries: pl.Series | list[bool],
    exits: pl.Series | list[bool],
    *,
    strategy_id: str,
    fill: str = "open_t+1",
) -> BacktestOutcome:
    """在全样本和末段样本外窗口上各跑一次现有撮合、并检查没有当日往返。"""
    if panel.is_empty():
        return BacktestOutcome(strategy_id, False, False, error="回测样本为空")
    frame = panel.with_columns(
        pl.Series("entry", list(entries)),
        pl.Series("exit", list(exits)),
    ).sort(["symbol", "date"])
    dates = sorted({as_date(value) for value in frame["date"].to_list()})
    if len(dates) < 2:
        return BacktestOutcome(strategy_id, False, False, error="样本不足以切出样本外窗口")
    split = max(1, (len(dates) * 2) // 3)
    if split >= len(dates):
        split = len(dates) - 1
    oos_dates = set(dates[split:])
    entry_col = frame["entry"]
    exit_col = frame["exit"]
    price = frame.drop(["entry", "exit"])
    config = MatcherConfig(
        matching=fill,  # type: ignore[arg-type]
        commission_pct=0.0002,
        stamp_tax_pct=0.0005,
        stamp_tax_double_sided=False,
        slippage_bps=5.0,
    )
    # 组合撮合是 A 股回测页的实际路径。单标的 simulate 的 open_t+1 位移在现有代码里
    # 会因掩码长度不一致报错, 这里不改那段实现, 避免动到别的结果。
    engine = BacktestEngine(repo=None)
    try:
        full = engine.simulate_portfolio(price, entry_col, exit_col, config)
        oos_frame = _slice_dates(frame, oos_dates)
        oos_price = oos_frame.drop(["entry", "exit"])
        if oos_price.is_empty():
            oos_trades: list = []
        else:
            oos_trades = engine.simulate_portfolio(
                oos_price, oos_frame["entry"], oos_frame["exit"], config,
            ).trades
    except Exception as exc:
        return BacktestOutcome(strategy_id, False, False, error=f"回测失败: {exc}")
    trades = [_trade_dict(trade) for trade in list(full.trades) + list(oos_trades)]
    same_day = sum(1 for trade in trades if trade["entry_date"] == trade["exit_date"])
    stats = full.stats or {}
    metrics = {
        "total_return": stats.get("total_return"),
        "sharpe": stats.get("sharpe"),
        "n_trades": stats.get("n_trades", 0),
    }
    error = None
    completed = True
    if same_day:
        completed = False
        error = "A股回测出现当天买入当天卖出"
    return BacktestOutcome(
        strategy_id=strategy_id,
        completed=completed,
        has_oos=True,
        trades=[_trade_dict(trade) for trade in full.trades],
        metrics=metrics,
        error=error,
        same_day_sells=same_day,
        oos_start=min(oos_dates).isoformat(),
        oos_end=max(oos_dates).isoformat(),
        fill=fill,
    )


def assert_no_same_day_round_trip(trades: list) -> None:
    """回归断言:成交的进出场不是同一天。"""
    for trade in trades:
        entry = as_date(trade.entry_date)
        exit_ = as_date(trade.exit_date)
        if entry == exit_:
            raise AssertionError(f"{trade.symbol} 在 {entry} 当天买入并卖出")


def _slice_dates(frame: pl.DataFrame, keep: set[date]) -> pl.DataFrame:
    mask = [as_date(value) in keep for value in frame["date"].to_list()]
    return frame.filter(pl.Series(mask))


def _trade_dict(trade) -> dict:
    return {
        "symbol": str(trade.symbol),
        "entry_date": as_date(trade.entry_date).isoformat(),
        "exit_date": as_date(trade.exit_date).isoformat(),
        "pnl_pct": trade.pnl_pct,
    }
