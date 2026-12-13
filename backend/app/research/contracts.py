"""Signal / TargetPosition / OrderIntent / Fill。

阶段 1 只落盘 Signal。其余三份只做校验、供后续模拟执行复用。
mode 只允许 paper。live 在模型层拒绝。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = 1

Direction = Literal["long", "exit", "flat"]
Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit"]
RiskDecision = Literal["pass", "reject", "adjusted"]
SizingMethod = Literal["equal", "score_weight", "custom"]
PaperMode = Literal["paper"]


def order_idempotency_key(
    *,
    account_id: str,
    run_id: str,
    strategy_id: str,
    symbol: str,
    side: str,
    trade_date: date,
) -> str:
    """下单幂等键。阶段 1 只定义、不生成订单。"""
    day = trade_date.isoformat() if isinstance(trade_date, date) else str(trade_date)
    return "|".join([account_id, run_id, strategy_id, symbol, side, day])


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = Field(default=SCHEMA_VERSION, ge=1)


class Signal(_Contract):
    signal_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    strategy_id: str = Field(min_length=1)
    strategy_version: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    market: Literal["cn", "hk", "us"]
    as_of: date
    snapshot_id: str = Field(min_length=1)
    direction: Direction
    score: float | None = None
    signal_ref: str | None = None
    generated_at: datetime


class TargetPosition(_Contract):
    target_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    strategy_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    market: Literal["cn", "hk", "us"]
    as_of: date
    snapshot_id: str = Field(min_length=1)
    target_weight: float = Field(ge=0, le=1)
    sizing_method: SizingMethod
    source_signal_ids: list[str]
    constraints_applied: list[str] = Field(default_factory=list)


class OrderIntent(_Contract):
    intent_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    strategy_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    market: Literal["cn", "hk", "us"]
    side: Side
    qty: int = Field(ge=1)
    order_type: OrderType
    limit_price: float | None = None
    trade_date: date
    mode: PaperMode
    risk_decision: RiskDecision
    risk_reasons: list[str] = Field(default_factory=list)
    created_at: datetime

    @model_validator(mode="after")
    def _check_key_and_price(self) -> OrderIntent:
        expected = order_idempotency_key(
            account_id=self.account_id,
            run_id=self.run_id,
            strategy_id=self.strategy_id,
            symbol=self.symbol,
            side=self.side,
            trade_date=self.trade_date,
        )
        if self.idempotency_key != expected:
            raise ValueError("idempotency_key 与 account_id、run_id、strategy_id、symbol、side、trade_date 不一致")
        if self.order_type == "limit" and self.limit_price is None:
            raise ValueError("limit 订单必须给出 limit_price")
        return self


class Fill(_Contract):
    fill_id: str = Field(min_length=1)
    intent_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    market: Literal["cn", "hk", "us"]
    side: Side
    qty: int = Field(ge=1)
    price: float = Field(gt=0)
    commission: float = Field(ge=0)
    stamp_tax: float = Field(ge=0)
    slippage: float = Field(ge=0)
    filled_at: datetime
    trade_date: date
    fill_model: str = Field(min_length=1)
    mode: PaperMode
