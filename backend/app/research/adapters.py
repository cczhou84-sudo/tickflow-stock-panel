"""把现有策略引擎和日 K 接到研究编排。编排本身不依赖这些重对象。"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta

import polars as pl

from app.research.backtest_batch import BacktestOutcome, run_holdout_backtest
from app.research.common import as_date
from app.research.contracts import Signal
from app.research.orchestrator import BacktestRequest, ScanRequest, StrategySpec
from app.research.signals import signal_from_row

logger = logging.getLogger(__name__)

_SYMBOL_CAP = 40
_LOOKBACK_DAYS = 120


def list_a_share_strategies(strategy_engine) -> list[StrategySpec]:
    if strategy_engine is None:
        return []
    specs: list[StrategySpec] = []
    for meta in strategy_engine.list_strategies():
        if not isinstance(meta, dict) or meta.get("research_only"):
            continue
        assets = meta.get("asset_types") or ["stock"]
        if "stock" not in assets:
            continue
        strategy_id = str(meta.get("id") or "")
        if not strategy_id:
            continue
        specs.append(StrategySpec(
            strategy_id=strategy_id,
            strategy_version=_version(meta),
            name=str(meta.get("name") or strategy_id),
            source=str(meta.get("source") or "builtin"),
        ))
    return specs


def scan_a_share(request: ScanRequest, *, repo, strategy_engine) -> list[Signal]:
    if strategy_engine is None or repo is None:
        raise RuntimeError("策略引擎或行情仓库不可用。无法扫描")
    if not request.strategies:
        return []
    from app.services.screener import ScreenerService

    screener = ScreenerService(repo, asset_type="stock", market="cn")
    strategy_ids = [spec.strategy_id for spec in request.strategies]
    context = screener.build_strategy_context(
        strategy_engine,
        request.trade_date,
        strategy_ids,
        market="cn",
    )
    signals: list[Signal] = []
    errors: list[str] = []
    versions = {spec.strategy_id: spec.strategy_version for spec in request.strategies}
    for strategy_id in strategy_ids:
        try:
            result = strategy_engine.run(strategy_id, context)
        except Exception as exc:
            errors.append(f"{strategy_id}: {exc}")
            continue
        version = versions.get(strategy_id, "unknown")
        for row in result.rows or []:
            symbol = row.get("symbol")
            if not symbol:
                continue
            score = None
            raw_score = (result.scores or {}).get(symbol)
            if isinstance(raw_score, (int, float)):
                score = float(raw_score)
            signal = signal_from_row(
                run_id=request.run_id,
                strategy_id=strategy_id,
                strategy_version=version,
                symbol=str(symbol),
                as_of=result.as_of,
                snapshot_id=request.snapshot_id,
                direction="long",
                score=score,
                signal_ref=row.get("signal_ref"),
            )
            if signal is not None:
                signals.append(signal)
    if errors:
        raise RuntimeError("策略扫描失败: " + "; ".join(errors))
    return signals


def backtest_a_share_batch(request: BacktestRequest, *, repo) -> list[BacktestOutcome]:
    if repo is None:
        raise RuntimeError("行情仓库不可用。无法回测")
    grouped: dict[str, list[Signal]] = {}
    for signal in request.signals:
        if signal.direction == "long":
            grouped.setdefault(signal.strategy_id, []).append(signal)
    symbols: list[str] = []
    for signal in request.signals:
        if signal.symbol not in symbols:
            symbols.append(signal.symbol)
        if len(symbols) >= _SYMBOL_CAP:
            break
    panel = _load_panel(repo, symbols, request.trade_date) if symbols else None
    outcomes: list[BacktestOutcome] = []
    for spec in request.strategies:
        own = grouped.get(spec.strategy_id, [])
        if not own:
            outcomes.append(BacktestOutcome(
                strategy_id=spec.strategy_id,
                completed=False,
                has_oos=False,
                error="当日无信号。未形成回测样本",
            ))
            continue
        if panel is None or panel.is_empty():
            outcomes.append(BacktestOutcome(
                strategy_id=spec.strategy_id,
                completed=False,
                has_oos=False,
                error="无法读取日K、回测未跑完",
            ))
            continue
        subset = panel.filter(pl.col("symbol").is_in([signal.symbol for signal in own]))
        if subset.is_empty():
            outcomes.append(BacktestOutcome(
                strategy_id=spec.strategy_id,
                completed=False,
                has_oos=False,
                error="信号标的没有可用日K",
            ))
            continue
        entries, exits = _masks(subset, own)
        outcome = run_holdout_backtest(subset, entries, exits, strategy_id=spec.strategy_id)
        if len(symbols) >= _SYMBOL_CAP and len({signal.symbol for signal in request.signals}) > _SYMBOL_CAP:
            outcome.metrics = {**outcome.metrics, "symbol_cap": _SYMBOL_CAP}
        outcomes.append(outcome)
    return outcomes


def _version(meta: dict) -> str:
    payload = {"id": meta.get("id"), "params": meta.get("params")}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _load_panel(repo, symbols: list[str], trade_date):
    columns = ["symbol", "date", "open", "high", "low", "close", "volume"]
    start = trade_date - timedelta(days=_LOOKBACK_DAYS)
    frames = []
    for symbol in symbols:
        try:
            frame = repo.get_daily(symbol, start, trade_date, columns=columns)
        except Exception as exc:
            logger.warning("research daily load failed %s: %s", symbol, exc)
            continue
        if frame is not None and not frame.is_empty():
            frames.append(frame)
    if not frames:
        return None
    return pl.concat(frames, how="diagonal_relaxed")


def _masks(panel: pl.DataFrame, signals: list[Signal]) -> tuple[list[bool], list[bool]]:
    marked: dict[str, set] = {}
    for signal in signals:
        marked.setdefault(signal.symbol, set()).add(signal.as_of)
    entries: list[bool] = []
    exits: list[bool] = []
    for row in panel.iter_rows(named=True):
        day = as_date(row["date"])
        days = marked.get(str(row["symbol"]), set())
        entries.append(day in days)
        exits.append(any(day > item for item in days))
    return entries, exits
