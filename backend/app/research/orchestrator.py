"""盘后研究编排:快照发布成功后才扫描、回测、落盘报告。"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.research.backtest_batch import BacktestOutcome
from app.research.common import (
    code_version,
    isoformat,
    new_id,
    research_root,
    sha256_bytes,
    sha256_json,
    utcnow,
    write_json,
)
from app.research.contracts import Signal
from app.research.lifecycle import LifecycleStore, verify_evidence
from app.research.policy import FeeStore, ThresholdStore, fee_disclosure
from app.research.runs import RunStore, business_key
from app.research.signals import dedupe, write_signals
from app.research.snapshots import SnapshotStore, dataset_content_hash

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class StrategySpec:
    strategy_id: str
    strategy_version: str
    name: str = ""
    source: str = "builtin"


@dataclass(frozen=True)
class ScanRequest:
    run_id: str
    snapshot_id: str
    trade_date: date
    market: str
    strategies: tuple[StrategySpec, ...]


@dataclass(frozen=True)
class BacktestRequest:
    run_id: str
    snapshot_id: str
    trade_date: date
    market: str
    strategies: tuple[StrategySpec, ...]
    signals: tuple[Signal, ...]


Scanner = Callable[[ScanRequest], list[Signal]]
Backtester = Callable[[BacktestRequest], list[BacktestOutcome]]


class ResearchOrchestrator:
    def __init__(
        self,
        data_dir: Path,
        *,
        scanner: Scanner,
        backtester: Backtester,
        version: str | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.root = research_root(self.data_dir)
        self.scanner = scanner
        self.backtester = backtester
        self.version = version or code_version()
        self.runs = RunStore(self.data_dir)
        self.snapshots = SnapshotStore(self.data_dir)
        self.lifecycle = LifecycleStore(self.data_dir)
        self.fees = FeeStore(self.data_dir)
        self.thresholds = ThresholdStore(self.data_dir)

    def on_data_ready(
        self,
        *,
        trade_date: date,
        market: str = "cn",
        validation: str,
        validation_error: str = "",
        datasets: list[dict] | None = None,
        trigger: str = "schedule",
        known_trading_dates: set[date] | None = None,
        strategies: list[StrategySpec] | None = None,
    ) -> dict:
        if market != "cn":
            return _not_started("阶段 1 只做 A 股")
        if not _is_trading_day(trade_date, known_trading_dates):
            return _not_started("非交易日、不产出新的交易日报告")

        specs = tuple(sorted(strategies or [], key=lambda item: item.strategy_id))
        datasets = list(datasets or [])
        day = trade_date.isoformat()
        pipeline_run_id = new_id("pipe")
        fee_config = self.fees.get("cn")
        thresholds = self.thresholds.get()
        research_hash = sha256_json({
            "strategies": [spec.__dict__ for spec in specs],
            "code_version": self.version,
            "fees": fee_config.to_dict(),
            "thresholds": thresholds.to_dict(),
        })
        content_hash = dataset_content_hash(datasets)
        data_hash = sha256_json({"content_hash": content_hash, "code_version": self.version})
        steps: list[dict] = []

        if validation != "passed":
            error = validation_error or "数据校验失败"
            if "未发布" not in error:
                error = f"{error}。未发布新快照"
            steps.append(self._write_step(
                pipeline_run_id=pipeline_run_id,
                step="data",
                trade_date=day,
                trigger=trigger,
                params_hash=data_hash,
                status="failed",
                error=error,
                input_snapshot_id="",
            ))
            self._skip_rest(steps, pipeline_run_id, day, trigger, research_hash, "", "因上游失败未运行")
            self._alert(error)
            return _done(pipeline_run_id, None, steps, "数据校验失败。未发布快照")

        data_run_id = new_id("run")
        snapshot, created = self.snapshots.publish(
            market="cn",
            trade_date=day,
            datasets=datasets,
            source_run_id=data_run_id,
        )
        previous = self.runs.find_succeeded(business_key("data", "cn", day, "", data_hash))
        data_ref = f"snapshot:{snapshot.snapshot_id}"
        output_hash = snapshot.content_hash
        if created and previous is None:
            steps.append(self._write_step(
                pipeline_run_id=pipeline_run_id,
                step="data",
                trade_date=day,
                trigger=trigger,
                params_hash=data_hash,
                status="succeeded",
                input_snapshot_id="",
                output_hash=output_hash,
                output_refs=[data_ref],
                run_id=data_run_id,
            ))
        else:
            steps.append(self._reuse_step(
                pipeline_run_id=pipeline_run_id,
                step="data",
                trade_date=day,
                trigger=trigger,
                params_hash=data_hash,
                input_snapshot_id="",
                previous=previous,
                output_hash=output_hash,
                output_refs=[data_ref],
            ))

        snapshot_id = snapshot.snapshot_id
        signal_key = business_key("signal", "cn", day, snapshot_id, research_hash)
        previous_signal = self.runs.find_succeeded(signal_key)
        signals: list[Signal] = []
        if previous_signal is not None:
            steps.append(self._reuse_step(
                pipeline_run_id=pipeline_run_id,
                step="signal",
                trade_date=day,
                trigger=trigger,
                params_hash=research_hash,
                input_snapshot_id=snapshot_id,
                previous=previous_signal,
            ))
            signals = _load_reused_signals(self.root, previous_signal)
        else:
            signal_run_id = new_id("run")
            started = utcnow()
            clock = time.perf_counter()
            try:
                scanned = self.scanner(ScanRequest(
                    signal_run_id, snapshot_id, trade_date, "cn", specs,
                ))
                signals = dedupe(scanned)
                for signal in signals:
                    if signal.snapshot_id != snapshot_id or signal.run_id != signal_run_id:
                        raise ValueError("信号必须带上本次 run_id 和 snapshot_id")
                    if signal.market != "cn":
                        raise ValueError("阶段 1 信号只允许 A 股")
                ref, digest = write_signals(self.root, signal_run_id, signals)
            except Exception as exc:
                steps.append(self._write_step(
                    pipeline_run_id=pipeline_run_id,
                    step="signal",
                    trade_date=day,
                    trigger=trigger,
                    params_hash=research_hash,
                    status="failed",
                    error=str(exc),
                    input_snapshot_id=snapshot_id,
                    run_id=signal_run_id,
                    started_at=started,
                    duration_ms=_elapsed(clock),
                ))
                self._skip_rest(
                    steps, pipeline_run_id, day, trigger, research_hash, snapshot_id,
                    "因上游失败未运行", start="backtest",
                )
                return _done(pipeline_run_id, snapshot_id, steps, str(exc))
            steps.append(self._write_step(
                pipeline_run_id=pipeline_run_id,
                step="signal",
                trade_date=day,
                trigger=trigger,
                params_hash=research_hash,
                status="succeeded",
                input_snapshot_id=snapshot_id,
                output_hash=digest,
                output_refs=[ref],
                run_id=signal_run_id,
                started_at=started,
                duration_ms=_elapsed(clock),
            ))

        backtest_key = business_key("backtest", "cn", day, snapshot_id, research_hash)
        previous_backtest = self.runs.find_succeeded(backtest_key)
        outcomes: list[BacktestOutcome] = []
        if previous_backtest is not None:
            steps.append(self._reuse_step(
                pipeline_run_id=pipeline_run_id,
                step="backtest",
                trade_date=day,
                trigger=trigger,
                params_hash=research_hash,
                input_snapshot_id=snapshot_id,
                previous=previous_backtest,
            ))
            outcomes = _load_reused_outcomes(self.root, previous_backtest)
        else:
            backtest_run_id = new_id("run")
            started = utcnow()
            clock = time.perf_counter()
            try:
                outcomes = list(self.backtester(BacktestRequest(
                    backtest_run_id, snapshot_id, trade_date, "cn", specs, tuple(signals),
                )))
                if any(item.same_day_sells for item in outcomes):
                    raise RuntimeError("A股回测批跑出现当天买入当天卖出、后续步骤不运行")
                ref, digest = _write_json_artifact(
                    self.root, f"backtests/{backtest_run_id}.json",
                    {"run_id": backtest_run_id, "outcomes": [item.to_dict() for item in outcomes]},
                )
            except Exception as exc:
                steps.append(self._write_step(
                    pipeline_run_id=pipeline_run_id,
                    step="backtest",
                    trade_date=day,
                    trigger=trigger,
                    params_hash=research_hash,
                    status="failed",
                    error=str(exc),
                    input_snapshot_id=snapshot_id,
                    run_id=backtest_run_id,
                    started_at=started,
                    duration_ms=_elapsed(clock),
                ))
                self._skip_rest(
                    steps, pipeline_run_id, day, trigger, research_hash, snapshot_id,
                    "因上游失败未运行", start="report",
                )
                return _done(pipeline_run_id, snapshot_id, steps, str(exc))
            steps.append(self._write_step(
                pipeline_run_id=pipeline_run_id,
                step="backtest",
                trade_date=day,
                trigger=trigger,
                params_hash=research_hash,
                status="succeeded",
                input_snapshot_id=snapshot_id,
                output_hash=digest,
                output_refs=[ref],
                run_id=backtest_run_id,
                started_at=started,
                duration_ms=_elapsed(clock),
            ))

        report_key = business_key("report", "cn", day, snapshot_id, research_hash)
        previous_report = self.runs.find_succeeded(report_key)
        if previous_report is not None:
            reused_report = self._reuse_step(
                pipeline_run_id=pipeline_run_id,
                step="report",
                trade_date=day,
                trigger=trigger,
                params_hash=research_hash,
                input_snapshot_id=snapshot_id,
                previous=previous_report,
            )
            steps.append(reused_report)
            self._promote(
                outcomes,
                thresholds,
                run_id=str(reused_report.get("run_id") or ""),
                report_ref=_first_report_ref(previous_report),
            )
        else:
            report_run_id = new_id("run")
            report_id = new_id("rpt")
            started = utcnow()
            clock = time.perf_counter()
            try:
                payload = self._report_payload(
                    pipeline_run_id=pipeline_run_id,
                    report_id=report_id,
                    trade_date=day,
                    snapshot_id=snapshot_id,
                    signals=signals,
                    outcomes=outcomes,
                    thresholds=thresholds,
                )
                ref, digest = _write_json_artifact(self.root, f"reports/{report_id}.json", payload)
            except Exception as exc:
                steps.append(self._write_step(
                    pipeline_run_id=pipeline_run_id,
                    step="report",
                    trade_date=day,
                    trigger=trigger,
                    params_hash=research_hash,
                    status="failed",
                    error=str(exc),
                    input_snapshot_id=snapshot_id,
                    run_id=report_run_id,
                    started_at=started,
                    duration_ms=_elapsed(clock),
                ))
                return _done(pipeline_run_id, snapshot_id, steps, str(exc))
            steps.append(self._write_step(
                pipeline_run_id=pipeline_run_id,
                step="report",
                trade_date=day,
                trigger=trigger,
                params_hash=research_hash,
                status="succeeded",
                input_snapshot_id=snapshot_id,
                output_hash=digest,
                output_refs=[ref],
                run_id=report_run_id,
                started_at=started,
                duration_ms=_elapsed(clock),
            ))
            self._promote(outcomes, thresholds, run_id=report_run_id, report_ref=ref)
        return _done(pipeline_run_id, snapshot_id, steps, "")

    def _promote(self, outcomes: list[BacktestOutcome], thresholds, *, run_id: str, report_ref: str | None) -> None:
        for outcome in outcomes:
            evidence = {
                "backtest_completed": outcome.completed,
                "has_oos": outcome.has_oos,
                "report_archived": True,
                "same_day_sells": outcome.same_day_sells,
                "metrics": outcome.metrics,
            }
            ok, _detail = verify_evidence(evidence, thresholds)
            if not ok or outcome.error:
                continue
            try:
                self.lifecycle.ensure_verified(
                    outcome.strategy_id,
                    evidence,
                    reason="回测已跑完、包含样本外检验、报告已归档",
                    run_id=run_id,
                    report_ref=report_ref,
                    thresholds=thresholds,
                )
            except Exception:
                logger.exception("lifecycle promote failed for %s", outcome.strategy_id)

    def _report_payload(
        self,
        *,
        pipeline_run_id: str,
        report_id: str,
        trade_date: str,
        snapshot_id: str,
        signals: list[Signal],
        outcomes: list[BacktestOutcome],
        thresholds,
    ) -> dict:
        notionals = []
        for outcome in outcomes:
            for trade in outcome.trades:
                price = trade.get("entry_price")
                if isinstance(price, (int, float)) and price > 0:
                    notionals.append(float(price) * 100)
        strategy_rows = []
        for outcome in outcomes:
            evidence = {
                "backtest_completed": outcome.completed,
                "has_oos": outcome.has_oos,
                "report_archived": True,
                "same_day_sells": outcome.same_day_sells,
                "metrics": outcome.metrics,
            }
            ok, detail = verify_evidence(evidence, thresholds)
            verified = ok and not outcome.error
            strategy_rows.append({
                **outcome.to_dict(),
                "verified": verified,
                "verification_note": detail if verified else (outcome.error or detail),
            })
        counts: dict[str, int] = {}
        for signal in signals:
            counts[signal.strategy_id] = counts.get(signal.strategy_id, 0) + 1
        return {
            "schema_version": 1,
            "report_id": report_id,
            "pipeline_run_id": pipeline_run_id,
            "trade_date": trade_date,
            "market": "cn",
            "market_label": "A股",
            "snapshot_id": snapshot_id,
            "mode": "research",
            "orders": [],
            "broker_requests": [],
            "signals_count": len(signals),
            "signals_by_strategy": counts,
            "strategies": strategy_rows,
            "fee_disclosure": fee_disclosure(self.fees.get("cn"), notionals=notionals),
            "metric_thresholds": thresholds.to_dict(),
            "oos_method": "holdout_window",
            "lot_size_note": "阶段 1 仅 A 股、回测整手仍为 100 股。港股每手与美股 1 股尚未接入。",
            "t_plus_note": "A 股批跑禁止当天买入当天卖出。按市场读取 t_plus 的改造尚未做、港美股流水线不在本阶段。",
            "backtest_scope_note": "批跑对当日信号标的做日期持有窗口的样本外回测、不是回测页的参数网格走步优化。",
        }

    def _reuse_step(
        self,
        *,
        pipeline_run_id: str,
        step: str,
        trade_date: str,
        trigger: str,
        params_hash: str,
        input_snapshot_id: str,
        previous: dict | None,
        output_hash: str | None = None,
        output_refs: list[str] | None = None,
    ) -> dict:
        refs = list(output_refs if output_refs is not None else (previous or {}).get("output_refs") or [])
        digest = output_hash if output_hash is not None else str((previous or {}).get("output_hash") or "")
        return self._write_step(
            pipeline_run_id=pipeline_run_id,
            step=step,
            trade_date=trade_date,
            trigger=trigger,
            params_hash=params_hash,
            status="succeeded",
            input_snapshot_id=input_snapshot_id,
            output_hash=digest,
            output_refs=refs,
            reuse="reused",
            reused_from=None if previous is None else previous.get("run_id"),
        )

    def _skip_rest(
        self,
        steps: list[dict],
        pipeline_run_id: str,
        trade_date: str,
        trigger: str,
        params_hash: str,
        snapshot_id: str,
        error: str,
        *,
        start: str = "signal",
    ) -> None:
        names = ("data", "signal", "backtest", "report")
        begin = names.index(start)
        for step in names[begin:]:
            if step == "data":
                continue
            steps.append(self._write_step(
                pipeline_run_id=pipeline_run_id,
                step=step,
                trade_date=trade_date,
                trigger=trigger,
                params_hash=params_hash,
                status="skipped",
                error=error,
                input_snapshot_id=snapshot_id,
            ))

    def _write_step(self, **kwargs) -> dict:
        started = kwargs.pop("started_at", None) or utcnow()
        duration_ms = kwargs.pop("duration_ms", 0)
        finished = utcnow()
        step = kwargs["step"]
        record = {
            "run_id": kwargs.pop("run_id", None) or new_id("run"),
            "pipeline_run_id": kwargs["pipeline_run_id"],
            "step": step,
            "trade_date": kwargs["trade_date"],
            "market": "cn",
            "trigger": kwargs["trigger"],
            "status": kwargs["status"],
            "input_snapshot_id": kwargs.get("input_snapshot_id") or "",
            "input_refs": [],
            "params_hash": kwargs["params_hash"],
            "code_version": self.version,
            "output_hash": kwargs.get("output_hash") or "",
            "output_refs": list(kwargs.get("output_refs") or []),
            "started_at": isoformat(started),
            "finished_at": isoformat(finished),
            "duration_ms": int(duration_ms),
            "error": kwargs.get("error"),
            "mode": "research",
            "reuse": kwargs.get("reuse"),
            "reuse_label": "复用已有结果" if kwargs.get("reuse") == "reused" else None,
            "reused_from": kwargs.get("reused_from"),
            "business_key": business_key(
                step,
                "cn",
                kwargs["trade_date"],
                kwargs.get("input_snapshot_id") or "",
                kwargs["params_hash"],
            ),
        }
        return self.runs.append(record)

    def _alert(self, message: str) -> None:
        try:
            from app.services import alert_store

            alert_store.append(self.data_dir, {
                "ts": int(time.time() * 1000),
                "rule_id": "research_snapshot",
                "source": "research",
                "type": "data_validation",
                "severity": "warn",
                "message": message,
                "symbol": "",
                "name": "",
            })
        except Exception:
            logger.warning("research alert failed", exc_info=True)


def _is_trading_day(day: date, known: set[date] | None) -> bool:
    if day.weekday() >= 5:
        return False
    if known is None or len(known) == 0:
        return True
    return day in known


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _not_started(reason: str) -> dict:
    return {
        "started": False,
        "reason": reason,
        "pipeline_run_id": None,
        "snapshot_id": None,
        "status": None,
        "steps": [],
    }


def _done(pipeline_run_id: str, snapshot_id: str | None, steps: list[dict], reason: str) -> dict:
    from app.research.runs import overall_status

    return {
        "started": True,
        "reason": reason,
        "pipeline_run_id": pipeline_run_id,
        "snapshot_id": snapshot_id,
        "status": overall_status(steps),
        "steps": steps,
    }


def _write_json_artifact(root: Path, relative: str, payload: dict) -> tuple[str, str]:
    path = root / relative
    write_json(path, payload)
    return relative, sha256_bytes(path.read_bytes())


def _first_report_ref(record: dict) -> str | None:
    for ref in record.get("output_refs") or []:
        text = str(ref)
        if text.startswith("reports/") and text.endswith(".json"):
            return text
    return None


def _load_reused_signals(root: Path, record: dict) -> list[Signal]:
    import polars as pl

    for ref in record.get("output_refs") or []:
        text = str(ref)
        if not text.endswith(".parquet"):
            continue
        path = root / text
        if not path.exists():
            return []
        frame = pl.read_parquet(path)
        signals = []
        for row in frame.to_dicts():
            try:
                signals.append(Signal.model_validate(row))
            except Exception:
                continue
        return signals
    return []


def _load_reused_outcomes(root: Path, record: dict) -> list[BacktestOutcome]:
    import json

    for ref in record.get("output_refs") or []:
        text = str(ref)
        if not text.startswith("backtests/"):
            continue
        path = root / text
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        outcomes = []
        for item in payload.get("outcomes") or []:
            if isinstance(item, dict):
                outcomes.append(BacktestOutcome(
                    strategy_id=str(item.get("strategy_id") or ""),
                    completed=bool(item.get("completed")),
                    has_oos=bool(item.get("has_oos")),
                    trades=list(item.get("trades") or []),
                    metrics=dict(item.get("metrics") or {}),
                    error=item.get("error"),
                    same_day_sells=int(item.get("same_day_sells") or 0),
                    oos_start=item.get("oos_start"),
                    oos_end=item.get("oos_end"),
                    oos_method=str(item.get("oos_method") or "holdout_window"),
                    fill=str(item.get("fill") or "open_t+1"),
                ))
        return outcomes
    return []
