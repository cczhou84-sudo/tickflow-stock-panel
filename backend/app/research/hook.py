"""数据管道成功之后启动 A 股研究。时钟本身不启动研究步骤。"""
from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path

from app.enriched_generation import EnrichedGenerationUnavailableError, get_enriched_generation
from app.market_time import CN_TZ
from app.research import adapters
from app.research.common import as_date, sha256_json
from app.research.orchestrator import ResearchOrchestrator

logger = logging.getLogger(__name__)


def maybe_start_cn_research(
    *,
    data_dir: Path,
    repo,
    strategy_engine,
    trigger: str,
    pipeline_result: dict | None = None,
    trade_date: date | None = None,
    known_trading_dates: set[date] | None = None,
) -> dict:
    """盘后数据任务已经成功时调用。失败只记研究运行、不改数据任务的成功状态。"""
    try:
        day = trade_date or datetime.now(CN_TZ).date()
        dates = known_trading_dates
        if dates is None:
            dates = trading_dates_from_repo(repo)
        if dates is not None and len(dates) == 0:
            dates = None
        validation, error, datasets = _datasets(Path(data_dir), pipeline_result or {})
        specs = adapters.list_a_share_strategies(strategy_engine)

        def scanner(request):
            return adapters.scan_a_share(request, repo=repo, strategy_engine=strategy_engine)

        def backtester(request):
            return adapters.backtest_a_share_batch(request, repo=repo)

        orchestrator = ResearchOrchestrator(
            data_dir,
            scanner=scanner,
            backtester=backtester,
        )
        result = orchestrator.on_data_ready(
            trade_date=day,
            market="cn",
            validation=validation,
            validation_error=error,
            datasets=datasets,
            trigger=trigger,
            known_trading_dates=dates,
            strategies=specs,
        )
        logger.info(
            "cn research pipeline started=%s status=%s snapshot=%s reason=%s",
            result.get("started"),
            result.get("status"),
            result.get("snapshot_id"),
            result.get("reason"),
        )
        return result
    except Exception:
        logger.exception("cn research pipeline failed after data success")
        return {"started": False, "reason": "研究流水线异常", "status": "failed", "steps": []}


def trading_dates_from_repo(repo) -> set[date] | None:
    """交易日来自现有日 K。读不到时返回 None、由调用方按工作日近似。"""
    if repo is None:
        return None
    try:
        rows = repo.db.execute("SELECT DISTINCT CAST(date AS VARCHAR) FROM kline_daily").fetchall()
    except Exception as exc:
        logger.info("trading calendar unavailable, weekday fallback: %s", exc)
        return None
    dates: set[date] = set()
    for row in rows:
        if not row or row[0] in (None, ""):
            continue
        try:
            dates.add(as_date(row[0]))
        except ValueError:
            continue
    return dates


def _datasets(data_dir: Path, pipeline_result: dict) -> tuple[str, str, list[dict]]:
    generation = None
    validation = "passed"
    error = ""
    try:
        generation = get_enriched_generation(data_dir, "stock", initialize=False)
    except EnrichedGenerationUnavailableError as exc:
        validation = "failed"
        error = f"enriched 尚未就绪。未发布新快照: {exc}"
    datasets = [
        {
            "name": "daily",
            "path": "kline_daily",
            "row_count": int(pipeline_result.get("daily_days") or 0),
            "sha256": sha256_json({
                "daily_days": pipeline_result.get("daily_days"),
                "generation": generation,
            }),
            "generation": generation,
        },
        {
            "name": "enriched",
            "path": "kline_daily_enriched",
            "row_count": int(pipeline_result.get("enriched_days") or 0),
            "sha256": sha256_json({
                "enriched_days": pipeline_result.get("enriched_days"),
                "generation": generation,
            }),
            "generation": generation,
        },
    ]
    if validation == "passed":
        bad = _bad_snapshots(data_dir)
        if bad:
            validation = "failed"
            error = f"存在盘中快照坏数据。未发布新快照: {bad}"
    return validation, error, datasets


def _bad_snapshots(data_dir: Path) -> str:
    try:
        from app.services.data_integrity import describe_issues, scan_recent_integrity

        issues = [issue for issue in scan_recent_integrity(data_dir) if issue.kind == "snapshot"]
    except Exception as exc:
        logger.warning("integrity scan skipped: %s", exc)
        return ""
    if not issues:
        return ""
    return describe_issues(issues)
