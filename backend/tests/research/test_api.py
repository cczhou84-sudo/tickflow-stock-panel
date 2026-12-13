"""只读运行状态接口。"""
import json
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.research.api import router
from app.research.backtest_batch import BacktestOutcome
from app.research.orchestrator import ResearchOrchestrator, StrategySpec
from app.research.signals import signal_from_row

DAY = date(2026, 12, 11)


def _seed(tmp_path):
    def scanner(request):
        signal = signal_from_row(
            run_id=request.run_id,
            strategy_id="alpha",
            strategy_version="v1",
            symbol="600000.SH",
            as_of=request.trade_date,
            snapshot_id=request.snapshot_id,
        )
        return [signal]

    def backtester(_request):
        return [BacktestOutcome(
            strategy_id="alpha",
            completed=True,
            has_oos=True,
            metrics={"total_return": 0.01},
            oos_start="2026-12-04",
            oos_end="2026-12-11",
        )]

    ResearchOrchestrator(tmp_path, scanner=scanner, backtester=backtester).on_data_ready(
        trade_date=DAY,
        validation="passed",
        datasets=[{
            "name": "daily",
            "path": "kline_daily",
            "row_count": 1,
            "sha256": "v1",
            "generation": "v1",
        }],
        known_trading_dates={DAY},
        strategies=[StrategySpec("alpha", "v1", "Alpha", "builtin")],
    )


def test_readonly_api_rejects_mode_change_and_orders(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    _seed(tmp_path)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    listed = client.get("/api/research/pipelines")
    assert listed.status_code == 200
    body = listed.json()
    assert body["live_enabled"] is False
    assert body["mode"] == "research"
    assert body["market_label"] == "A股"
    pipeline_id = body["pipelines"][0]["pipeline_run_id"]

    denied_mode = client.post(f"/api/research/pipelines/{pipeline_id}/mode", json={"mode": "live"})
    denied_order = client.post("/api/research/orders", json={"symbol": "600000.SH", "mode": "live"})
    assert denied_mode.status_code == 405
    assert denied_order.status_code == 405
    assert "只读" in denied_mode.json()["detail"]
    assert "实盘" in denied_order.json()["detail"]

    detail = client.get(f"/api/research/pipelines/{pipeline_id}")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["mode"] == "research"
    assert payload["live_enabled"] is False
    assert payload["orders"] == []
    assert payload["report"]["orders"] == []
    assert payload["signals_count"] == 1
    assert payload["signals"][0]["snapshot_id"] == payload["snapshot_id"]
    assert payload["report_available"] is True

    report = client.get(f"/api/research/pipelines/{pipeline_id}/report")
    assert report.status_code == 200
    assert "最低佣金未计入" in report.json()["fee_disclosure"]["note"]

    lifecycle = client.get("/api/research/lifecycle")
    assert lifecycle.status_code == 200
    states = {item["strategy_id"]: item for item in lifecycle.json()["strategies"]}
    assert states["alpha"]["state"] == "verified"
    assert states["alpha"]["executable"] is False
    assert lifecycle.json()["live_enabled"] is False
    stored = json.loads((tmp_path / "user_data" / "research" / "lifecycle" / "alpha.json").read_text(encoding="utf-8"))
    assert stored["state"] == "verified"
