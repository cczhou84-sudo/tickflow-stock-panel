"""已发布的数据快照。校验失败不写文件、内容相同则复用、不覆盖旧快照。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.research.common import file_lock, isoformat, research_root, sha256_json, utcnow, write_json

_ID_RE = re.compile(r"^[a-z]{2}-\d{4}-\d{2}-\d{2}-\d{2,}$")


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    market: str
    trade_date: str
    datasets: list[dict]
    content_hash: str
    validation: str
    published_at: str
    source_run_id: str

    def to_dict(self) -> dict:
        return {
            "snapshot_id": self.snapshot_id,
            "market": self.market,
            "trade_date": self.trade_date,
            "datasets": self.datasets,
            "content_hash": self.content_hash,
            "validation": self.validation,
            "published_at": self.published_at,
            "source_run_id": self.source_run_id,
        }


class SnapshotStore:
    def __init__(self, data_dir: Path) -> None:
        self.root = research_root(data_dir) / "snapshots"

    def publish(
        self,
        *,
        market: str,
        trade_date: str,
        datasets: list[dict],
        source_run_id: str,
        published_at: datetime | None = None,
    ) -> tuple[Snapshot, bool]:
        """返回 (快照, 是否新发布)。内容哈希已存在时复用旧文件。"""
        content_hash = dataset_content_hash(datasets)
        with file_lock(self.root):
            existing = self.find(market, trade_date, content_hash)
            if existing is not None:
                return existing, False
            seq = self._next_seq(market, trade_date)
            snapshot_id = f"{market}-{trade_date}-{seq:02d}"
            snapshot = Snapshot(
                snapshot_id=snapshot_id,
                market=market,
                trade_date=trade_date,
                datasets=list(datasets),
                content_hash=content_hash,
                validation="passed",
                published_at=isoformat(published_at or utcnow()),
                source_run_id=source_run_id,
            )
            path = self._path(snapshot_id)
            if path.exists():
                raise FileExistsError(f"快照已存在: {snapshot_id}")
            write_json(path, snapshot.to_dict())
            return snapshot, True

    def find(self, market: str, trade_date: str, content_hash: str) -> Snapshot | None:
        for snapshot in self.list_all():
            if (
                snapshot.market == market
                and snapshot.trade_date == trade_date
                and snapshot.content_hash == content_hash
            ):
                return snapshot
        return None

    def get(self, snapshot_id: str) -> Snapshot | None:
        path = self._path(snapshot_id)
        if not path.exists():
            return None
        return _load(path)

    def list_all(self) -> list[Snapshot]:
        if not self.root.exists():
            return []
        snapshots = [_load(path) for path in sorted(self.root.glob("*.json"))]
        return [item for item in snapshots if item is not None]

    def _next_seq(self, market: str, trade_date: str) -> int:
        prefix = f"{market}-{trade_date}-"
        seq = 0
        for snapshot in self.list_all():
            if snapshot.snapshot_id.startswith(prefix):
                tail = snapshot.snapshot_id[len(prefix):]
                if tail.isdigit():
                    seq = max(seq, int(tail))
        return seq + 1

    def _path(self, snapshot_id: str) -> Path:
        if not _ID_RE.fullmatch(snapshot_id):
            raise ValueError(f"非法 snapshot_id: {snapshot_id}")
        return self.root / f"{snapshot_id}.json"


def dataset_content_hash(datasets: list[dict]) -> str:
    return sha256_json(_normalize_datasets(datasets))


def _normalize_datasets(datasets: list[dict]) -> list[dict]:
    return sorted(datasets, key=lambda item: str(item.get("name", "")))


def _load(path: Path) -> Snapshot | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("validation") != "passed":
        return None
    try:
        return Snapshot(
            snapshot_id=str(raw["snapshot_id"]),
            market=str(raw["market"]),
            trade_date=str(raw["trade_date"]),
            datasets=list(raw.get("datasets") or []),
            content_hash=str(raw["content_hash"]),
            validation="passed",
            published_at=str(raw["published_at"]),
            source_run_id=str(raw.get("source_run_id") or ""),
        )
    except KeyError:
        return None
