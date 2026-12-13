"""研究步骤只在快照可发布后启动。"""
from datetime import date

from app.enriched_generation import get_enriched_generation
from app.jobs import daily_pipeline
from app.research import adapters
from app.research.backtest_batch import BacktestOutcome
from app.research.hook import maybe_start_cn_research
from app.research.signals import signal_from_row

DAY = date(2026, 12, 11)


class _Engine:
    def list_strategies(self, **_kwargs):
        return [{
            "id": "alpha",
            "name": "Alpha",
            "asset_types": ["stock"],
            "source": "builtin",
            "params": [],
        }]


def test_scheduler_does_not_start_research_when_pipeline_does_not_succeed(monkeypatch):
    calls = []
    monkeypatch.setattr(daily_pipeline, "_run_tracked", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(daily_pipeline, "_start_research_after_pipeline", lambda result: calls.append(result))
    monkeypatch.setattr("app.services.mining_schedule.run_weekly_mining", lambda _state: None)

    daily_pipeline._scheduled_pipeline_task(lambda: None)

    assert calls == []


def test_scheduler_starts_research_after_pipeline_result(monkeypatch):
    calls = []
    monkeypatch.setattr(daily_pipeline, "_run_tracked", lambda *_args, **_kwargs: {"daily_days": 2})
    monkeypatch.setattr(daily_pipeline, "_start_research_after_pipeline", lambda result: calls.append(result))
    monkeypatch.setattr("app.services.mining_schedule.run_weekly_mining", lambda _state: {"ok": True})

    daily_pipeline._scheduled_pipeline_task(lambda: None)

    assert calls == [{"daily_days": 2}]


def test_hook_without_ready_generation_does_not_scan(tmp_path, monkeypatch):
    scans = []
    monkeypatch.setattr(adapters, "scan_a_share", lambda *_args, **_kwargs: scans.append(1))
    result = maybe_start_cn_research(
        data_dir=tmp_path,
        repo=None,
        strategy_engine=_Engine(),
        trigger="schedule",
        pipeline_result={"daily_days": 1, "enriched_days": 1},
        trade_date=DAY,
        known_trading_dates={DAY},
    )
    assert result["started"] is True
    assert result["status"] == "failed"
    assert result["snapshot_id"] is None
    assert scans == []
    assert list((tmp_path / "user_data" / "research" / "snapshots").glob("*.json")) == []


def test_hook_after_ready_generation_reuses_on_repeat(tmp_path, monkeypatch):
    get_enriched_generation(tmp_path, "stock", initialize=True)
    scans = {"n": 0}

    def scan(request, **_kwargs):
        scans["n"] += 1
        signal = signal_from_row(
            run_id=request.run_id,
            strategy_id="alpha",
            strategy_version="v1",
            symbol="600000.SH",
            as_of=request.trade_date,
            snapshot_id=request.snapshot_id,
        )
        return [signal]

    def backtest(_request, **_kwargs):
        return [BacktestOutcome(
            strategy_id="alpha",
            completed=True,
            has_oos=True,
            metrics={"total_return": 0.01},
            oos_start="2026-12-04",
            oos_end="2026-12-11",
        )]

    monkeypatch.setattr(adapters, "scan_a_share", scan)
    monkeypatch.setattr(adapters, "backtest_a_share_batch", backtest)
    kwargs = {
        "data_dir": tmp_path,
        "repo": object(),
        "strategy_engine": _Engine(),
        "trigger": "schedule",
        "pipeline_result": {"daily_days": 4, "enriched_days": 4},
        "trade_date": DAY,
        "known_trading_dates": {DAY},
    }
    first = maybe_start_cn_research(**kwargs)
    second = maybe_start_cn_research(**kwargs)
    assert first["status"] == "succeeded"
    assert first["snapshot_id"]
    assert scans["n"] == 1
    assert second["status"] == "succeeded"
    assert scans["n"] == 1
    assert any(step.get("reuse") == "reused" for step in second["steps"])
