"""策略生命周期迁移。"""
import pytest

from app.research.lifecycle import LifecycleError, LifecycleStore


def _evidence(**overrides):
    payload = {
        "backtest_completed": True,
        "has_oos": True,
        "report_archived": True,
        "same_day_sells": 0,
        "metrics": {"total_return": 0.01},
    }
    payload.update(overrides)
    return payload


def test_verified_requires_completed_oos_and_archived_report(tmp_path):
    store = LifecycleStore(tmp_path)
    store.transition("alpha", "verified", reason="通过", evidence=_evidence())
    assert store.get("alpha")["state"] == "verified"
    assert store.get("alpha")["schedulable"] is True
    assert store.get("alpha")["executable"] is False

    for field, value in (
        ("backtest_completed", False),
        ("has_oos", False),
        ("report_archived", False),
    ):
        with pytest.raises(LifecycleError):
            store.transition("beta", "verified", reason="不够", evidence=_evidence(**{field: value}))
        assert store.get("beta")["state"] == "researching"
    assert store.get("beta")["rejections"]


def test_illegal_jump_is_rejected_and_recorded(tmp_path):
    store = LifecycleStore(tmp_path)
    with pytest.raises(LifecycleError):
        store.transition("alpha", "live_candidate", reason="跳步")
    record = store.get("alpha")
    assert record["state"] == "researching"
    assert record["rejections"][-1]["to"] == "live_candidate"


def test_paper_can_return_to_verified_and_history_stays(tmp_path):
    store = LifecycleStore(tmp_path)
    store.transition("alpha", "verified", reason="通过", evidence=_evidence())
    store.transition("alpha", "paper", reason="进入模拟")
    store.transition("alpha", "verified", reason="退回已验证")
    record = store.get("alpha")
    assert record["state"] == "verified"
    assert [item["to"] for item in record["history"]] == ["verified", "paper", "verified"]


def test_any_state_can_disable_and_reenable_must_reverify(tmp_path):
    store = LifecycleStore(tmp_path)
    store.transition("alpha", "verified", reason="通过", evidence=_evidence(), report_ref="reports/a.json")
    store.transition("alpha", "paper", reason="模拟")
    store.transition("alpha", "live_candidate", reason="预留")
    record = store.get("alpha")
    assert record["state"] == "live_candidate"
    assert record["executable"] is False
    assert "不可执行" in record["display"]
    store.transition("alpha", "disabled", reason="停用")
    assert store.get("alpha")["state"] == "disabled"
    assert store.get("alpha")["history"]
    store.transition("alpha", "researching", reason="重新研究")
    restarted = store.get("alpha")
    assert restarted["state"] == "researching"
    assert restarted["evidence"] is None
    assert len(restarted["history"]) == 5


def test_disabled_from_researching(tmp_path):
    store = LifecycleStore(tmp_path)
    store.transition("alpha", "disabled", reason="停用")
    assert store.get("alpha")["state"] == "disabled"
