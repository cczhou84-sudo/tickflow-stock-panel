"""只读运行状态。不接受改执行模式、也不接受订单。"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

from app.config import settings
from app.research.common import research_root, resolve_under
from app.research.lifecycle import LifecycleStore
from app.research.policy import FeeStore, ThresholdStore, fee_disclosure
from app.research.runs import RunStore
from app.research.signals import read_signals

router = APIRouter(prefix="/api/research", tags=["research"])

_READONLY = "运行状态接口只读。不能提交订单或切换到实盘"


def _dir() -> Path:
    return Path(settings.data_dir)


@router.get("/pipelines")
def list_pipelines(limit: int = 100) -> dict:
    pipelines = RunStore(_dir()).list_pipelines(limit=max(1, min(limit, 500)))
    return {
        "pipelines": pipelines,
        "mode": "research",
        "live_enabled": False,
        "market": "cn",
        "market_label": "A股",
    }


@router.get("/pipelines/{pipeline_run_id}")
def get_pipeline(pipeline_run_id: str) -> dict:
    store = RunStore(_dir())
    pipeline = store.get_pipeline(pipeline_run_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="运行不存在")
    root = research_root(_dir())
    pipeline["signals"] = _signals_for(root, pipeline.get("steps") or [])
    pipeline["signals_count"] = len(pipeline["signals"])
    pipeline["report"] = _read_report(root, pipeline.get("report_ref"))
    pipeline["orders"] = []
    pipeline["live_enabled"] = False
    return pipeline


@router.get("/pipelines/{pipeline_run_id}/report")
def get_report(pipeline_run_id: str) -> dict:
    pipeline = RunStore(_dir()).get_pipeline(pipeline_run_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="运行不存在")
    report = _read_report(research_root(_dir()), pipeline.get("report_ref"))
    if report is None:
        raise HTTPException(status_code=404, detail="报告不存在")
    return report


@router.get("/lifecycle")
def list_lifecycle() -> dict:
    data_dir = _dir()
    thresholds = ThresholdStore(data_dir).get()
    return {
        "strategies": LifecycleStore(data_dir).list_records(),
        "default_state": "researching",
        "default_label": "研究中",
        "metric_thresholds": thresholds.to_dict(),
        "fee_disclosure": fee_disclosure(FeeStore(data_dir).get("cn")),
        "live_enabled": False,
        "executable": False,
    }


@router.post("/orders")
def reject_orders() -> None:
    raise HTTPException(status_code=405, detail=_READONLY)


@router.post("/pipelines/{pipeline_run_id}/mode")
def reject_mode(pipeline_run_id: str) -> None:
    _ = pipeline_run_id
    raise HTTPException(status_code=405, detail=_READONLY)


def _signals_for(root: Path, steps: list[dict]) -> list[dict]:
    for step in steps:
        if step.get("step") != "signal" or step.get("status") != "succeeded":
            continue
        for ref in step.get("output_refs") or []:
            text = str(ref)
            if not text.endswith(".parquet"):
                continue
            try:
                path = resolve_under(root, text)
            except ValueError:
                return []
            rows = read_signals(path)
            summary = []
            for row in rows:
                summary.append({
                    "strategy_id": row.get("strategy_id"),
                    "symbol": row.get("symbol"),
                    "as_of": row.get("as_of"),
                    "snapshot_id": row.get("snapshot_id"),
                    "direction": row.get("direction"),
                    "score": row.get("score"),
                })
            return summary
    return []


def _read_report(root: Path, ref: str | None) -> dict | None:
    if not ref:
        return None
    try:
        path = resolve_under(root, ref)
    except ValueError:
        return None
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None
