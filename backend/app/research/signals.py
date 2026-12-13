"""把策略扫描结果收成 Signal、并按 run + 策略 + 标的 + 方向去重。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import polars as pl

from app.markets import market_of, normalize_symbol
from app.research.common import new_id, sha256_bytes, utcnow
from app.research.contracts import Signal

_COLUMNS = {
    "signal_id": pl.Utf8,
    "run_id": pl.Utf8,
    "strategy_id": pl.Utf8,
    "strategy_version": pl.Utf8,
    "symbol": pl.Utf8,
    "market": pl.Utf8,
    "as_of": pl.Utf8,
    "snapshot_id": pl.Utf8,
    "direction": pl.Utf8,
    "score": pl.Float64,
    "signal_ref": pl.Utf8,
    "generated_at": pl.Utf8,
    "schema_version": pl.Int64,
}


def dedupe(signals: list[Signal]) -> list[Signal]:
    """同一 run、策略、标的、方向只留一条、分数高的优先。"""
    best: dict[tuple[str, str, str, str], Signal] = {}
    for signal in signals:
        key = (signal.run_id, signal.strategy_id, signal.symbol, signal.direction)
        current = best.get(key)
        if current is None:
            best[key] = signal
            continue
        current_score = current.score if current.score is not None else float("-inf")
        new_score = signal.score if signal.score is not None else float("-inf")
        if new_score > current_score:
            best[key] = signal
    return list(best.values())


def signal_from_row(
    *,
    run_id: str,
    strategy_id: str,
    strategy_version: str,
    symbol: str,
    as_of,
    snapshot_id: str,
    direction: str = "long",
    score: float | None = None,
    signal_ref: str | None = None,
    generated_at: datetime | None = None,
) -> Signal | None:
    normalized = normalize_symbol(str(symbol))
    market = market_of(normalized)
    if market != "cn":
        return None
    return Signal(
        signal_id=new_id("sig"),
        run_id=run_id,
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        symbol=normalized,
        market="cn",
        as_of=as_of,
        snapshot_id=snapshot_id,
        direction=direction,  # type: ignore[arg-type]
        score=score,
        signal_ref=signal_ref,
        generated_at=generated_at or utcnow(),
    )


def write_signals(root: Path, run_id: str, signals: list[Signal]) -> tuple[str, str]:
    relative = f"signals/{run_id}.parquet"
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [signal.model_dump(mode="json") for signal in signals]
    frame = pl.DataFrame(rows, schema=_COLUMNS) if rows else pl.DataFrame(schema=_COLUMNS)
    frame.write_parquet(path)
    return relative, sha256_bytes(path.read_bytes())


def read_signals(path: Path, *, limit: int = 200) -> list[dict]:
    if not path.exists():
        return []
    frame = pl.read_parquet(path)
    if frame.is_empty():
        return []
    return frame.head(limit).to_dicts()
