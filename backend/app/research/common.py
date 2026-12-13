"""研究记录共用的标识、哈希和原子写入。"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

# 行为修订号。VERSION 文件在本阶段仍是基线 v0.1.88、修订号用来让研究参数哈希
# 随本模块的结果口径变化、避免同一 VERSION 下复用旧结果。
RESEARCH_REVISION = "1"

_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}


def research_root(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / "user_data" / "research"


def file_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def utcnow() -> datetime:
    return datetime.now(UTC)


def isoformat(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def code_version() -> str:
    path = Path(__file__).resolve().parents[3] / "VERSION"
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        text = "unknown"
    return f"{text or 'unknown'}+research{RESEARCH_REVISION}"


def sha256_json(payload: object) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def append_jsonl(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, default=str)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def as_date(value: date | datetime | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def resolve_under(root: Path, ref: str) -> Path:
    """只允许读取研究目录内的相对路径。"""
    if not ref or ref.startswith(("/", "\\")) or ".." in Path(ref).parts:
        raise ValueError("非法产物路径")
    path = (root / ref).resolve()
    root_resolved = root.resolve()
    if path != root_resolved and root_resolved not in path.parents:
        raise ValueError("产物路径越出研究目录")
    return path
