"""监控规则只能绑定已验证策略。"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import monitor_rules as monitor_rules_api
from app.config import settings
from app.research.lifecycle import LifecycleStore


def _evidence():
    return {
        "backtest_completed": True,
        "has_oos": True,
        "report_archived": True,
        "same_day_sells": 0,
        "metrics": {},
    }


class _Engine:
    def get(self, strategy_id):
        return SimpleNamespace(meta={
            "id": strategy_id,
            "asset_types": ["stock"],
            "timeframes": ["1d"],
        })

    def validate_context(self, _strategy, _context):
        return None


def _request(tmp_path):
    repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        resolve_asset_type=lambda _symbol: "stock",
    )
    state = SimpleNamespace(
        repo=repo,
        strategy_engine=_Engine(),
        monitor_engine=None,
        capabilities=None,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _model(strategy_id: str):
    return monitor_rules_api.RuleModel(
        id="rule_alpha",
        name="策略监控",
        type="strategy",
        scope="all",
        strategy_id=strategy_id,
        notify_events=["buy_signal"],
    )


def test_researching_strategy_cannot_bind(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    with pytest.raises(HTTPException) as raised:
        monitor_rules_api.save_rule(_model("alpha"), _request(tmp_path))
    assert raised.value.status_code == 400
    assert "已验证" in raised.value.detail


def test_verified_strategy_can_bind(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    LifecycleStore(tmp_path).transition("alpha", "verified", reason="通过", evidence=_evidence())
    saved = monitor_rules_api.save_rule(_model("alpha"), _request(tmp_path))
    assert saved["ok"] is True
    assert saved["rule"]["strategy_id"] == "alpha"
