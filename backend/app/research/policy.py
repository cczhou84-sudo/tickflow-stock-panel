"""按市场配置的最低佣金、过户费、以及可配置的回测指标门槛。

默认都不设数字。未设置时报告必须标明未计入。不能补一个假定值。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.research.common import file_lock, research_root, write_json


@dataclass(frozen=True)
class MarketFeeConfig:
    market: str
    min_commission: float | None = None
    transfer_fee_rate: float | None = None

    def to_dict(self) -> dict:
        return {
            "market": self.market,
            "min_commission": self.min_commission,
            "transfer_fee_rate": self.transfer_fee_rate,
        }


def fee_disclosure(config: MarketFeeConfig, *, notionals: list[float] | None = None) -> dict:
    """报告用的费用说明。

    最低佣金和过户费未写入撮合引擎、避免改动未设置时的既有 A 股成交结果。
    已配置时、报告按成交额估算调整额并标明已配置。未配置时调整额为空。
    """
    min_set = config.min_commission is not None
    transfer_set = config.transfer_fee_rate is not None
    notes: list[str] = []
    if min_set:
        notes.append(f"最低佣金已配置为 {config.min_commission}")
    else:
        notes.append("最低佣金未计入")
    if transfer_set:
        notes.append(f"过户费已配置为费率 {config.transfer_fee_rate}")
    else:
        notes.append("过户费未计入")
    notes.append("撮合引擎仍只按佣金比例、印花税和滑点成交")

    adjustment: float | None = None
    if min_set or transfer_set:
        # 佣金比例沿用撮合配置的既有默认、不新编一个费率。
        from app.backtest.engine import MatcherConfig

        matcher = MatcherConfig()
        commission_pct = matcher.fees_pct if matcher.commission_pct is None else matcher.commission_pct
        adjustment = 0.0
        for notional in notionals or []:
            if notional <= 0:
                continue
            if config.min_commission is not None:
                adjustment += max(0.0, config.min_commission - notional * commission_pct)
            if config.transfer_fee_rate is not None:
                adjustment += notional * config.transfer_fee_rate
        adjustment = round(adjustment, 4)
        if not notionals:
            notes.append("本批没有可估算的成交额、已配置项的调整额为 0")

    return {
        **config.to_dict(),
        "min_commission_included": min_set,
        "transfer_fee_included": transfer_set,
        "research_fee_adjustment": adjustment,
        "note": "。".join(notes),
    }


class FeeStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = research_root(data_dir) / "market_fees.json"

    def get(self, market: str) -> MarketFeeConfig:
        data = self._read()
        raw = data.get(market) if isinstance(data.get(market), dict) else {}
        min_commission = raw.get("min_commission")
        transfer = raw.get("transfer_fee_rate")
        return MarketFeeConfig(
            market=market,
            min_commission=None if min_commission is None else float(min_commission),
            transfer_fee_rate=None if transfer is None else float(transfer),
        )

    def set(
        self,
        market: str,
        *,
        min_commission: float | None,
        transfer_fee_rate: float | None,
    ) -> MarketFeeConfig:
        if min_commission is not None and min_commission < 0:
            raise ValueError("最低佣金不能为负")
        if transfer_fee_rate is not None and transfer_fee_rate < 0:
            raise ValueError("过户费率不能为负")
        with file_lock(self.path):
            data = self._read()
            data[market] = {
                "min_commission": min_commission,
                "transfer_fee_rate": transfer_fee_rate,
            }
            write_json(self.path, data)
        return self.get(market)

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return loaded if isinstance(loaded, dict) else {}


@dataclass(frozen=True)
class MetricThresholds:
    min_total_return: float | None = None
    min_sharpe: float | None = None

    def to_dict(self) -> dict:
        unset = self.min_total_return is None and self.min_sharpe is None
        return {
            "min_total_return": self.min_total_return,
            "min_sharpe": self.min_sharpe,
            "note": "未设置" if unset else "已配置",
        }

    def allow(self, metrics: dict | None) -> tuple[bool, str]:
        metrics = metrics or {}
        if self.min_total_return is None and self.min_sharpe is None:
            return True, "指标门槛未设置"
        if self.min_total_return is not None:
            value = metrics.get("total_return")
            if value is None or float(value) < self.min_total_return:
                return False, "未达到已配置的收益率门槛"
        if self.min_sharpe is not None:
            value = metrics.get("sharpe")
            if value is None or float(value) < self.min_sharpe:
                return False, "未达到已配置的夏普门槛"
        return True, "已达到已配置的指标门槛"


class ThresholdStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = research_root(data_dir) / "metric_thresholds.json"

    def get(self) -> MetricThresholds:
        if not self.path.exists():
            return MetricThresholds()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return MetricThresholds()
        if not isinstance(raw, dict):
            return MetricThresholds()
        return MetricThresholds(
            min_total_return=_optional_float(raw.get("min_total_return")),
            min_sharpe=_optional_float(raw.get("min_sharpe")),
        )

    def set(self, thresholds: MetricThresholds) -> None:
        with file_lock(self.path):
            write_json(self.path, {
                "min_total_return": thresholds.min_total_return,
                "min_sharpe": thresholds.min_sharpe,
            })


def _optional_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    return float(value)  # type: ignore[arg-type]
