"""快照触发、幂等和步骤失败。"""
import json
from datetime import date

import pytest

from app.research.backtest_batch import BacktestOutcome
from app.research.orchestrator import ResearchOrchestrator, StrategySpec
from app.research.policy import MetricThresholds, ThresholdStore
from app.research.signals import signal_from_row

DAY = date(2026, 12, 11)
KNOWN = {date(2026, 12, 10), DAY}
SPEC = StrategySpec("alpha", "v1", "Alpha", "builtin")


def _datasets(token: str = "v1") -> list[dict]:
    return [
        {"name": "daily", "path": "kline_daily", "row_count": 3, "sha256": token, "generation": token},
        {
            "name": "enriched",
            "path": "kline_daily_enriched",
            "row_count": 3,
            "sha256": token,
            "generation": token,
        },
    ]


def _orchestrator(tmp_path, scanner, backtester):
    return ResearchOrchestrator(tmp_path, scanner=scanner, backtester=backtester)


def _passing_backtest():
    def backtester(_request):
        return [BacktestOutcome(
            strategy_id="alpha",
            completed=True,
            has_oos=True,
            metrics={"total_return": 0.02, "sharpe": 0.4, "n_trades": 1},
            oos_start="2026-12-04",
            oos_end="2026-12-11",
        )]
    return backtester


def _scanning(counter: dict):
    def scanner(request):
        counter["n"] = counter.get("n", 0) + 1
        signal = signal_from_row(
            run_id=request.run_id,
            strategy_id="alpha",
            strategy_version="v1",
            symbol="600000.SH",
            as_of=request.trade_date,
            snapshot_id=request.snapshot_id,
        )
        assert signal is not None
        return [signal]
    return scanner


def _run(orch, **overrides):
    payload = {
        "trade_date": DAY,
        "market": "cn",
        "validation": "passed",
        "datasets": _datasets(),
        "trigger": "schedule",
        "known_trading_dates": KNOWN,
        "strategies": [SPEC],
    }
    payload.update(overrides)
    return orch.on_data_ready(**payload)


def test_validation_failure_does_not_publish_or_scan(tmp_path):
    scans = {}
    backs = {}

    def scanner(_request):
        scans["n"] = scans.get("n", 0) + 1
        return []

    def backtester(_request):
        backs["n"] = 1
        return []

    result = _run(
        _orchestrator(tmp_path, scanner, backtester),
        validation="failed",
        validation_error="日K缺口",
    )
    assert result["started"] is True
    assert result["snapshot_id"] is None
    assert result["status"] == "failed"
    statuses = {step["step"]: step["status"] for step in result["steps"]}
    assert statuses == {
        "data": "failed",
        "signal": "skipped",
        "backtest": "skipped",
        "report": "skipped",
    }
    assert "未发布新快照" in result["steps"][0]["error"]
    assert scans == {}
    assert backs == {}
    assert list((tmp_path / "user_data" / "research" / "snapshots").glob("*.json")) == []
    alert = (tmp_path / "user_data" / "alerts.jsonl").read_text(encoding="utf-8")
    assert "未发布新快照" in alert


def test_snapshot_success_chains_scan_backtest_and_report(tmp_path):
    scans = {}
    result = _run(_orchestrator(tmp_path, _scanning(scans), _passing_backtest()))
    assert result["status"] == "succeeded"
    assert result["snapshot_id"] == "cn-2026-12-11-01"
    assert scans["n"] == 1
    for step in result["steps"]:
        assert step["run_id"]
        assert step["status"] == "succeeded"
        assert step["output_hash"]
        assert step["duration_ms"] >= 0
        if step["step"] != "data":
            assert step["input_snapshot_id"] == result["snapshot_id"]
    report_ref = next(step["output_refs"][0] for step in result["steps"] if step["step"] == "report")
    report = json.loads((tmp_path / "user_data" / "research" / report_ref).read_text(encoding="utf-8"))
    assert report["orders"] == []
    assert report["snapshot_id"] == result["snapshot_id"]
    assert report["signals_count"] == 1
    assert "最低佣金未计入" in report["fee_disclosure"]["note"]
    assert "过户费未计入" in report["fee_disclosure"]["note"]
    lifecycle = json.loads(
        (tmp_path / "user_data" / "research" / "lifecycle" / "alpha.json").read_text(encoding="utf-8")
    )
    assert lifecycle["state"] == "verified"


def test_repeat_reuses_result_and_new_snapshot_keeps_the_old_one(tmp_path):
    scans = {}
    backs = {"n": 0}

    def backtester(request):
        backs["n"] += 1
        return _passing_backtest()(request)

    orch = _orchestrator(tmp_path, _scanning(scans), backtester)
    first = _run(orch)
    second = _run(orch)
    assert scans["n"] == 1
    assert backs["n"] == 1
    assert second["snapshot_id"] == first["snapshot_id"]
    assert any(step["reuse"] == "reused" and step["reuse_label"] == "复用已有结果" for step in second["steps"])
    assert any(step.get("reused_from") for step in second["steps"])
    reports = list((tmp_path / "user_data" / "research" / "reports").glob("*.json"))
    assert len(reports) == 1

    third = _run(orch, datasets=_datasets("v2"))
    assert scans["n"] == 2
    assert third["snapshot_id"] == "cn-2026-12-11-02"
    assert (tmp_path / "user_data" / "research" / "snapshots" / "cn-2026-12-11-01.json").exists()
    assert (tmp_path / "user_data" / "research" / "snapshots" / "cn-2026-12-11-02.json").exists()
    assert len(list((tmp_path / "user_data" / "research" / "reports").glob("*.json"))) == 2


def test_failed_step_skips_the_rest(tmp_path):
    backs = {}

    def scanner(_request):
        raise RuntimeError("扫描中断")

    def backtester(_request):
        backs["n"] = 1
        return []

    result = _run(_orchestrator(tmp_path, scanner, backtester))
    statuses = {step["step"]: step["status"] for step in result["steps"]}
    assert statuses["data"] == "succeeded"
    assert statuses["signal"] == "failed"
    assert statuses["backtest"] == "skipped"
    assert statuses["report"] == "skipped"
    assert result["status"] == "failed"
    assert backs == {}
    assert "因上游失败未运行" in result["steps"][-1]["error"]
    assert list((tmp_path / "user_data" / "research" / "reports").glob("*.json")) == []


def test_backtest_failure_does_not_archive_a_successful_report(tmp_path):
    def backtester(_request):
        raise RuntimeError("回测中断")

    result = _run(_orchestrator(tmp_path, _scanning({}), backtester))
    statuses = {step["step"]: step["status"] for step in result["steps"]}
    assert statuses["backtest"] == "failed"
    assert statuses["report"] == "skipped"
    assert statuses["report"] != "succeeded"


def test_same_day_sell_stops_the_report(tmp_path):
    def backtester(_request):
        return [BacktestOutcome(
            strategy_id="alpha",
            completed=False,
            has_oos=True,
            same_day_sells=1,
            error="A股回测出现当天买入当天卖出",
        )]

    result = _run(_orchestrator(tmp_path, _scanning({}), backtester))
    assert result["status"] == "failed"
    assert {step["step"]: step["status"] for step in result["steps"]}["report"] == "skipped"


def test_non_trading_day_and_other_markets_do_not_start(tmp_path):
    scans = {}

    def scanner(_request):
        scans["n"] = 1
        return []

    orch = _orchestrator(tmp_path, scanner, _passing_backtest())
    weekend = _run(orch, trade_date=date(2026, 12, 12))
    holiday = _run(orch, trade_date=DAY, known_trading_dates={date(2026, 12, 10)})
    offshore = _run(orch, market="hk")
    assert weekend["started"] is False
    assert holiday["started"] is False
    assert offshore["started"] is False
    assert scans == {}
    assert not (tmp_path / "user_data" / "research" / "runs.jsonl").exists()


def test_metric_threshold_blocks_verified(tmp_path):
    ThresholdStore(tmp_path).set(MetricThresholds(min_total_return=0.5))
    result = _run(_orchestrator(tmp_path, _scanning({}), _passing_backtest()))
    assert result["status"] == "succeeded"
    lifecycle = json.loads(
        (tmp_path / "user_data" / "research" / "lifecycle" / "alpha.json").read_text(encoding="utf-8")
    ) if (tmp_path / "user_data" / "research" / "lifecycle" / "alpha.json").exists() else {"state": "researching"}
    assert lifecycle["state"] == "researching"


def test_incomplete_backtest_is_not_verified(tmp_path):
    def backtester(_request):
        return [BacktestOutcome(strategy_id="alpha", completed=True, has_oos=False, error="缺少样本外")]

    result = _run(_orchestrator(tmp_path, _scanning({}), backtester))
    assert result["status"] == "succeeded"
    assert not (tmp_path / "user_data" / "research" / "lifecycle" / "alpha.json").exists()


@pytest.mark.parametrize("market", ["cn"])
def test_signal_rows_carry_snapshot(tmp_path, market):
    _ = market
    result = _run(_orchestrator(tmp_path, _scanning({}), _passing_backtest()))
    signal_ref = next(step["output_refs"][0] for step in result["steps"] if step["step"] == "signal")
    import polars as pl
    frame = pl.read_parquet(tmp_path / "user_data" / "research" / signal_ref)
    row = frame.to_dicts()[0]
    assert row["strategy_id"] == "alpha"
    assert row["symbol"] == "600000.SH"
    assert row["snapshot_id"] == result["snapshot_id"]
    assert str(row["as_of"]).startswith("2026-12-11")
