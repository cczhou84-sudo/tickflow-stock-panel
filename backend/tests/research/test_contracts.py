"""契约、费用披露和运行记录只追加。"""
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from app.research.contracts import Fill, OrderIntent, Signal, TargetPosition, order_idempotency_key
from app.research.policy import FeeStore, MarketFeeConfig, MetricThresholds, fee_disclosure
from app.research.runs import RunStore


def _now() -> datetime:
    return datetime(2026, 12, 11, 8, 0, tzinfo=UTC)


def test_signal_requires_snapshot_and_as_of():
    with pytest.raises(ValidationError):
        Signal.model_validate({"signal_id": "sig", "strategy_id": "alpha"})
    signal = Signal(
        signal_id="sig_1",
        run_id="run_1",
        strategy_id="alpha",
        strategy_version="v1",
        symbol="600000.SH",
        market="cn",
        as_of=date(2026, 12, 11),
        snapshot_id="cn-2026-12-11-01",
        direction="long",
        generated_at=_now(),
    )
    assert signal.snapshot_id == "cn-2026-12-11-01"
    assert signal.score is None


def test_order_intent_rejects_live_and_checks_idempotency_key():
    day = date(2026, 12, 11)
    key = order_idempotency_key(
        account_id="paper",
        run_id="run_1",
        strategy_id="alpha",
        symbol="600000.SH",
        side="buy",
        trade_date=day,
    )
    intent = OrderIntent(
        intent_id="ord_1",
        idempotency_key=key,
        run_id="run_1",
        account_id="paper",
        target_id="tgt_1",
        strategy_id="alpha",
        symbol="600000.SH",
        market="cn",
        side="buy",
        qty=100,
        order_type="market",
        trade_date=day,
        mode="paper",
        risk_decision="pass",
        created_at=_now(),
    )
    assert intent.mode == "paper"
    assert intent.idempotency_key == "paper|run_1|alpha|600000.SH|buy|2026-12-11"
    with pytest.raises(ValidationError):
        OrderIntent(
            intent_id="ord_2",
            idempotency_key=key,
            run_id="run_1",
            account_id="paper",
            target_id="tgt_1",
            strategy_id="alpha",
            symbol="600000.SH",
            market="cn",
            side="buy",
            qty=100,
            order_type="market",
            trade_date=day,
            mode="live",
            risk_decision="pass",
            created_at=_now(),
        )
    raw = intent.model_dump()
    raw["idempotency_key"] = "other"
    with pytest.raises(ValidationError):
        OrderIntent.model_validate(raw)


def test_target_and_fill_link_identifiers():
    target = TargetPosition(
        target_id="tgt_1",
        run_id="run_1",
        account_id="paper",
        strategy_id="alpha",
        symbol="600000.SH",
        market="cn",
        as_of=date(2026, 12, 11),
        snapshot_id="cn-2026-12-11-01",
        target_weight=0.1,
        sizing_method="equal",
        source_signal_ids=["sig_1"],
    )
    fill = Fill(
        fill_id="fill_1",
        intent_id="ord_1",
        account_id=target.account_id,
        symbol=target.symbol,
        market="cn",
        side="buy",
        qty=100,
        price=10,
        commission=0,
        stamp_tax=0,
        slippage=0,
        filled_at=_now(),
        trade_date=date(2026, 12, 11),
        fill_model="open_t+1",
        mode="paper",
    )
    assert fill.intent_id == "ord_1"
    assert target.source_signal_ids == ["sig_1"]


def test_fee_defaults_are_unset_and_reported():
    disclosure = fee_disclosure(MarketFeeConfig(market="cn"))
    assert disclosure["min_commission"] is None
    assert disclosure["transfer_fee_rate"] is None
    assert disclosure["min_commission_included"] is False
    assert disclosure["transfer_fee_included"] is False
    assert "最低佣金未计入" in disclosure["note"]
    assert "过户费未计入" in disclosure["note"]
    assert disclosure["research_fee_adjustment"] is None


def test_configured_fee_is_counted_in_disclosure(tmp_path):
    store = FeeStore(tmp_path)
    config = store.set("cn", min_commission=5, transfer_fee_rate=0.00001)
    disclosure = fee_disclosure(config, notionals=[1000])
    assert disclosure["min_commission_included"] is True
    assert disclosure["transfer_fee_included"] is True
    assert disclosure["research_fee_adjustment"] > 0
    assert "未计入" not in disclosure["note"]


def test_thresholds_default_unset():
    ok, note = MetricThresholds().allow({"total_return": -0.5, "sharpe": -1})
    assert ok is True
    assert note == "指标门槛未设置"
    blocked, reason = MetricThresholds(min_total_return=0.1).allow({"total_return": 0.0})
    assert blocked is False
    assert "收益率" in reason


def test_runs_are_not_capped_at_pipeline_job_limit(tmp_path):
    store = RunStore(tmp_path)
    for index in range(51):
        store.append({
            "run_id": f"run_{index}",
            "pipeline_run_id": f"pipe_{index}",
            "step": "data",
            "trade_date": "2026-12-11",
            "market": "cn",
            "trigger": "manual",
            "status": "succeeded",
            "business_key": f"data|cn|2026-12-11||h{index}",
            "output_hash": "x",
            "output_refs": [],
            "duration_ms": 1,
            "mode": "research",
        })
    assert len(store.all_records()) == 51
    assert len(store.list_pipelines(limit=100)) == 51
