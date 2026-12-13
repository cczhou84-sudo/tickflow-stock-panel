"""策略生命周期。挖掘候选的状态不并入这里。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.research.common import file_lock, isoformat, research_root, utcnow, write_json
from app.research.policy import MetricThresholds

STATES = ("researching", "verified", "paper", "live_candidate", "disabled")

LABELS = {
    "researching": "研究中",
    "verified": "已验证",
    "paper": "模拟中",
    "live_candidate": "实盘候选",
    "disabled": "已停用",
}

# 实盘候选只预留显示。任何状态都可停用。模拟中可以退回已验证。
_ALLOWED = {
    ("researching", "verified"),
    ("verified", "paper"),
    ("paper", "live_candidate"),
    ("verified", "researching"),
    ("paper", "verified"),
    ("researching", "disabled"),
    ("verified", "disabled"),
    ("paper", "disabled"),
    ("live_candidate", "disabled"),
    ("disabled", "researching"),
}

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


class LifecycleError(ValueError):
    pass


class LifecycleStore:
    def __init__(self, data_dir: Path) -> None:
        self.root = research_root(data_dir) / "lifecycle"

    def get(self, strategy_id: str) -> dict:
        _check_id(strategy_id)
        path = self._path(strategy_id)
        if not path.exists():
            return _blank(strategy_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _blank(strategy_id)
        if not isinstance(raw, dict):
            return _blank(strategy_id)
        raw.setdefault("history", [])
        raw.setdefault("rejections", [])
        return _public(raw)

    def list_records(self) -> list[dict]:
        if not self.root.exists():
            return []
        records = []
        for path in sorted(self.root.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(raw, dict) and raw.get("strategy_id"):
                records.append(_public(raw))
        return records

    def transition(
        self,
        strategy_id: str,
        to_state: str,
        *,
        reason: str,
        actor: str = "system",
        run_id: str | None = None,
        report_ref: str | None = None,
        evidence: dict | None = None,
        thresholds: MetricThresholds | None = None,
    ) -> dict:
        if to_state not in STATES:
            raise LifecycleError(f"未知状态: {to_state}")
        _check_id(strategy_id)
        path = self._path(strategy_id)
        with file_lock(path):
            current = self._read_raw(strategy_id)
            from_state = str(current.get("state") or "researching")
            if (from_state, to_state) not in _ALLOWED:
                self._reject(current, from_state, to_state, reason or "非法状态迁移", actor)
                write_json(path, current)
                raise LifecycleError(f"不允许从{LABELS.get(from_state, from_state)}进入{LABELS.get(to_state, to_state)}")
            if (from_state, to_state) == ("researching", "verified"):
                ok, detail = verify_evidence(evidence, thresholds or MetricThresholds())
                if not ok:
                    self._reject(current, from_state, to_state, detail, actor)
                    write_json(path, current)
                    raise LifecycleError(detail)
                current["evidence"] = evidence
            if to_state == "researching" and from_state == "disabled":
                # 重新启用后必须重新验证、不沿用停用前的证据。
                current["evidence"] = None
            now = isoformat(utcnow())
            current["state"] = to_state
            current["updated_at"] = now
            if run_id:
                current["last_run_id"] = run_id
            if report_ref:
                current["report_ref"] = report_ref
            history = list(current.get("history") or [])
            history.append({
                "at": now,
                "from": from_state,
                "to": to_state,
                "reason": reason,
                "actor": actor,
                "run_id": run_id,
            })
            current["history"] = history
            write_json(path, current)
            return _public(current)

    def ensure_verified(
        self,
        strategy_id: str,
        evidence: dict,
        *,
        reason: str,
        run_id: str,
        report_ref: str | None,
        thresholds: MetricThresholds,
    ) -> bool:
        """只把研究中推进到已验证。已验证只更新最近一次运行、不改历史状态。"""
        current = self.get(strategy_id)
        state = current["state"]
        if state == "verified":
            self._touch(strategy_id, run_id=run_id, report_ref=report_ref)
            return False
        if state != "researching":
            return False
        self.transition(
            strategy_id,
            "verified",
            reason=reason,
            actor="system",
            run_id=run_id,
            report_ref=report_ref,
            evidence=evidence,
            thresholds=thresholds,
        )
        return True

    def _touch(self, strategy_id: str, *, run_id: str, report_ref: str | None) -> None:
        path = self._path(strategy_id)
        with file_lock(path):
            current = self._read_raw(strategy_id)
            if current.get("state") != "verified":
                return
            current["last_run_id"] = run_id
            if report_ref:
                current["report_ref"] = report_ref
            current["updated_at"] = isoformat(utcnow())
            write_json(path, current)

    def _read_raw(self, strategy_id: str) -> dict:
        path = self._path(strategy_id)
        if not path.exists():
            return _blank(strategy_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _blank(strategy_id)
        if not isinstance(raw, dict):
            return _blank(strategy_id)
        raw.setdefault("history", [])
        raw.setdefault("rejections", [])
        raw.setdefault("strategy_id", strategy_id)
        return raw

    def _reject(self, current: dict, from_state: str, to_state: str, reason: str, actor: str) -> None:
        rejections = list(current.get("rejections") or [])
        rejections.append({
            "at": isoformat(utcnow()),
            "from": from_state,
            "to": to_state,
            "reason": reason,
            "actor": actor,
        })
        current["rejections"] = rejections

    def _path(self, strategy_id: str) -> Path:
        return self.root / f"{strategy_id}.json"


def verify_evidence(evidence: dict | None, thresholds: MetricThresholds) -> tuple[bool, str]:
    if not evidence:
        return False, "缺少回测证据"
    if not evidence.get("backtest_completed"):
        return False, "回测未跑完"
    if not evidence.get("has_oos"):
        return False, "缺少样本外检验"
    if not evidence.get("report_archived"):
        return False, "报告未归档"
    if int(evidence.get("same_day_sells") or 0) > 0:
        return False, "存在当天买入当天卖出"
    return thresholds.allow(evidence.get("metrics") if isinstance(evidence.get("metrics"), dict) else {})


def is_verified(data_dir: Path, strategy_id: str) -> bool:
    if not strategy_id or not _ID_RE.fullmatch(strategy_id):
        return False
    return LifecycleStore(data_dir).get(strategy_id)["state"] == "verified"


def _check_id(strategy_id: str) -> None:
    if not _ID_RE.fullmatch(strategy_id):
        raise LifecycleError(f"非法 strategy_id: {strategy_id}")


def _blank(strategy_id: str) -> dict:
    return _public({
        "strategy_id": strategy_id,
        "state": "researching",
        "updated_at": None,
        "history": [],
        "rejections": [],
        "evidence": None,
        "last_run_id": None,
        "report_ref": None,
    })


def _public(raw: dict) -> dict:
    state = str(raw.get("state") or "researching")
    if state not in LABELS:
        state = "researching"
    note = "预留、不可执行" if state == "live_candidate" else ""
    return {
        "strategy_id": raw.get("strategy_id"),
        "state": state,
        "label": LABELS[state],
        "note": note,
        "display": "实盘候选(预留, 不可执行)" if state == "live_candidate" else LABELS[state],
        "executable": False,
        "schedulable": state == "verified",
        "updated_at": raw.get("updated_at"),
        "history": list(raw.get("history") or []),
        "rejections": list(raw.get("rejections") or []),
        "evidence": raw.get("evidence"),
        "last_run_id": raw.get("last_run_id"),
        "report_ref": raw.get("report_ref"),
    }
