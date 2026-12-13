"""追加型 runs。不受管道任务 50 条上限影响、成功结果按业务键复用。"""
from __future__ import annotations

from pathlib import Path

from app.research.common import append_jsonl, file_lock, read_jsonl, research_root

STEP_ORDER = {"data": 0, "signal": 1, "backtest": 2, "report": 3}


def business_key(
    step: str,
    market: str,
    trade_date: str,
    input_snapshot_id: str,
    params_hash: str,
) -> str:
    return "|".join([step, market, trade_date, input_snapshot_id, params_hash])


def overall_status(steps: list[dict]) -> str:
    statuses = [str(step.get("status") or "") for step in steps]
    if any(status == "failed" for status in statuses):
        return "failed"
    if any(status == "running" for status in statuses):
        return "running"
    if any(status == "cancelled" for status in statuses):
        return "cancelled"
    if statuses and all(status == "succeeded" for status in statuses):
        return "succeeded"
    if any(status == "skipped" for status in statuses):
        return "skipped"
    return "pending"


class RunStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = research_root(data_dir) / "runs.jsonl"

    def append(self, record: dict) -> dict:
        """追加一条。调用方传入的 attempt 会被按业务键重算。"""
        stored = dict(record)
        key = str(stored.get("business_key") or "")
        if not key:
            raise ValueError("runs 记录缺少 business_key")
        with file_lock(self.path):
            existing = read_jsonl(self.path)
            stored["attempt"] = 1 + sum(1 for item in existing if item.get("business_key") == key)
            append_jsonl(self.path, stored)
        return stored

    def all_records(self) -> list[dict]:
        with file_lock(self.path):
            return read_jsonl(self.path)

    def find_succeeded(self, key: str) -> dict | None:
        found: dict | None = None
        for record in self.all_records():
            if record.get("business_key") == key and record.get("status") == "succeeded":
                found = record
        return found

    def list_pipelines(self, *, limit: int = 100) -> list[dict]:
        grouped: dict[str, list[dict]] = {}
        for record in self.all_records():
            pipeline_id = str(record.get("pipeline_run_id") or "")
            if pipeline_id:
                grouped.setdefault(pipeline_id, []).append(record)
        items = [_pipeline_view(pipeline_id, steps) for pipeline_id, steps in grouped.items()]
        items.sort(key=lambda item: item.get("started_at") or "", reverse=True)
        return items[:limit]

    def get_pipeline(self, pipeline_run_id: str) -> dict | None:
        steps = [
            record for record in self.all_records()
            if record.get("pipeline_run_id") == pipeline_run_id
        ]
        if not steps:
            return None
        return _pipeline_view(pipeline_run_id, steps, include_steps=True)


def _pipeline_view(pipeline_run_id: str, steps: list[dict], *, include_steps: bool = False) -> dict:
    ordered = sorted(steps, key=lambda step: STEP_ORDER.get(str(step.get("step")), 99))
    head = ordered[0]
    started = [step.get("started_at") for step in ordered if step.get("started_at")]
    finished = [step.get("finished_at") for step in ordered if step.get("finished_at")]
    duration = sum(int(step.get("duration_ms") or 0) for step in ordered)
    report_ref = _report_ref(ordered)
    view = {
        "pipeline_run_id": pipeline_run_id,
        "trade_date": head.get("trade_date"),
        "market": head.get("market"),
        "trigger": head.get("trigger"),
        "mode": head.get("mode") or "research",
        "status": overall_status(ordered),
        "started_at": min(started) if started else None,
        "finished_at": max(finished) if finished else None,
        "duration_ms": duration,
        "snapshot_id": _snapshot_id(ordered),
        "report_available": report_ref is not None and overall_status(ordered) == "succeeded",
        "report_ref": report_ref,
        "reused": any(step.get("reuse") == "reused" for step in ordered),
        "live_enabled": False,
        "code_version": head.get("code_version"),
    }
    if include_steps:
        view["steps"] = ordered
    return view


def _snapshot_id(steps: list[dict]) -> str | None:
    for step in steps:
        if step.get("step") != "data":
            continue
        for ref in step.get("output_refs") or []:
            text = str(ref)
            if text.startswith("snapshot:"):
                return text.split(":", 1)[1]
    for step in steps:
        if step.get("input_snapshot_id"):
            return str(step["input_snapshot_id"])
    return None


def _report_ref(steps: list[dict]) -> str | None:
    for step in steps:
        if step.get("step") != "report" or step.get("status") != "succeeded":
            continue
        for ref in step.get("output_refs") or []:
            text = str(ref)
            if text.startswith("reports/") and text.endswith(".json"):
                return text
    return None
