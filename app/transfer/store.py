from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .errors import (
    TransferConflictError,
    TransferError,
    TransferNotFoundError,
    TransferStoreError,
    TransferVersionError,
)
from .graph import evaluate
from .models import BatchDefinition, Segment

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    batch_id        TEXT PRIMARY KEY,
    categories      TEXT NOT NULL,
    slots           TEXT NOT NULL,
    period_labels   TEXT NOT NULL,
    current_version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS segments (
    batch_id         TEXT NOT NULL,
    segment_id       TEXT NOT NULL,
    is_planned       INTEGER NOT NULL,
    actual_arrival   TEXT,
    period           TEXT,
    category_index   INTEGER,
    slot_index       INTEGER,
    on_time_deadline TEXT,
    PRIMARY KEY (batch_id, segment_id)
);
CREATE TABLE IF NOT EXISTS versions (
    batch_id    TEXT NOT NULL,
    version     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    edge_count  INTEGER NOT NULL,
    edges       TEXT NOT NULL,
    result      TEXT NOT NULL,
    PRIMARY KEY (batch_id, version)
);
CREATE INDEX IF NOT EXISTS idx_versions_batch ON versions (batch_id, version);
"""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


class TransferStore:
    """SQLite 持久化；每个进程一个共享连接，写操作串行化。"""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    def _load_batch(self, batch_id: str) -> BatchDefinition:
        row = self._conn.execute(
            "SELECT * FROM batches WHERE batch_id = ?", (batch_id,)
        ).fetchone()
        if row is None:
            raise TransferNotFoundError(
                f"批编号 {batch_id} 不存在。",
                [{"code": "unknown_batch", "batch_id": batch_id}],
            )
        seg_rows = self._conn.execute(
            "SELECT * FROM segments WHERE batch_id = ? ORDER BY segment_id",
            (batch_id,),
        ).fetchall()
        segments: dict[str, Segment] = {}
        for seg_row in seg_rows:
            segments[seg_row["segment_id"]] = Segment(
                segment_id=seg_row["segment_id"],
                is_planned=bool(seg_row["is_planned"]),
                actual_arrival=_parse_iso(seg_row["actual_arrival"]),
                period=seg_row["period"],
                category_index=seg_row["category_index"],
                slot_index=seg_row["slot_index"],
                on_time_deadline=_parse_iso(seg_row["on_time_deadline"]),
            )
        return BatchDefinition(
            batch_id=row["batch_id"],
            categories=tuple(json.loads(row["categories"])),
            slots=tuple(json.loads(row["slots"])),
            period_labels=tuple(json.loads(row["period_labels"])),
            segments=segments,
            current_version=row["current_version"],
        )

    def _insert_version(
        self,
        conn: sqlite3.Connection,
        batch_id: str,
        version: int,
        edges: list[tuple[str, str]],
        result: dict[str, Any],
    ) -> None:
        conn.execute(
            "INSERT INTO versions (batch_id, version, created_at, edge_count, edges, result)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                batch_id,
                version,
                datetime.now(timezone.utc).isoformat(),
                len(edges),
                json.dumps([list(edge) for edge in edges], ensure_ascii=False),
                json.dumps(result, ensure_ascii=False),
            ),
        )

    def create_batch(self, batch: BatchDefinition) -> dict[str, Any]:
        """登记新批；初版无接续（version=1，边为空）。"""
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                existing = self._conn.execute(
                    "SELECT 1 FROM batches WHERE batch_id = ?", (batch.batch_id,)
                ).fetchone()
                if existing is not None:
                    raise TransferConflictError(
                        f"批编号 {batch.batch_id} 已存在。",
                        [{"code": "duplicate_batch_id", "batch_id": batch.batch_id}],
                    )

                self._conn.execute(
                    "INSERT INTO batches (batch_id, categories, slots, period_labels, current_version)"
                    " VALUES (?, ?, ?, ?, 1)",
                    (
                        batch.batch_id,
                        json.dumps(list(batch.categories), ensure_ascii=False),
                        json.dumps(list(batch.slots), ensure_ascii=False),
                        json.dumps(list(batch.period_labels), ensure_ascii=False),
                    ),
                )
                self._conn.executemany(
                    "INSERT INTO segments (batch_id, segment_id, is_planned, actual_arrival,"
                    " period, category_index, slot_index, on_time_deadline)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            batch.batch_id,
                            seg.segment_id,
                            1 if seg.is_planned else 0,
                            _iso(seg.actual_arrival),
                            seg.period,
                            seg.category_index,
                            seg.slot_index,
                            _iso(seg.on_time_deadline),
                        )
                        for seg in batch.segments.values()
                    ],
                )

                result = evaluate(batch, [])
                self._insert_version(self._conn, batch.batch_id, 1, [], result)
                self._conn.execute("COMMIT")
            except TransferError:
                self._conn.execute("ROLLBACK")
                raise
            except sqlite3.Error as exc:
                self._safe_rollback()
                raise TransferStoreError(
                    "建批写入失败，已回滚，未产生任何数据。",
                    [{"code": "sqlite_error", "detail": str(exc)}],
                ) from exc

        return self.get_snapshot(batch.batch_id)

    def replace_connections(
        self,
        batch_id: str,
        expected_version: int,
        edges: list[tuple[str, str]],
        compute: Callable[[BatchDefinition, list[tuple[str, str]]], dict[str, Any]] = evaluate,
    ) -> dict[str, Any]:
        """整表换报：版号一致且校验通过才原子写入新版，否则原样保留。"""
        with self._lock:
            batch = self._load_batch(batch_id)
            if expected_version != batch.current_version:
                raise TransferVersionError(
                    f"所见版号 {expected_version} 已过期，当前版号为 {batch.current_version}；本次换报退回。",
                    [
                        {
                            "code": "stale_version",
                            "expected_version": expected_version,
                            "current_version": batch.current_version,
                        }
                    ],
                )

            # 先在事务外完成领域校验：退回不触碰数据库，旧版完整可查。
            result = compute(batch, edges)
            new_version = batch.current_version + 1

            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._insert_version(
                    self._conn, batch_id, new_version, edges, result
                )
                self._conn.execute(
                    "UPDATE batches SET current_version = ? WHERE batch_id = ?",
                    (new_version, batch_id),
                )
                self._conn.execute("COMMIT")
            except sqlite3.Error as exc:
                self._safe_rollback()
                raise TransferStoreError(
                    "换报写入失败，已回滚，沿用原关系和结果。",
                    [{"code": "sqlite_error", "detail": str(exc)}],
                ) from exc

        return self.get_snapshot(batch_id)

    def _safe_rollback(self) -> None:
        try:
            self._conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------------
    def get_snapshot(self, batch_id: str, version: int | None = None) -> dict[str, Any]:
        """取数；不指定版号时返回当前版，指定版号可查任意完整旧版。"""
        with self._lock:
            batch = self._load_batch(batch_id)
            wanted = batch.current_version if version is None else version
            row = self._conn.execute(
                "SELECT * FROM versions WHERE batch_id = ? AND version = ?",
                (batch_id, wanted),
            ).fetchone()
            if row is None:
                raise TransferNotFoundError(
                    f"批 {batch_id} 不存在版号 {wanted}。",
                    [
                        {
                            "code": "unknown_version",
                            "batch_id": batch_id,
                            "version": wanted,
                            "current_version": batch.current_version,
                        }
                    ],
                )
            result = json.loads(row["result"])
            edges = json.loads(row["edges"])

        return {
            "batch_id": batch_id,
            "version": wanted,
            "current_version": batch.current_version,
            "created_at": row["created_at"],
            "route_categories": list(batch.categories),
            "time_slots": list(batch.slots),
            "period_labels": {
                "baseline": batch.period_labels[0],
                "current": batch.period_labels[1],
            },
            "connections": [
                {"from_segment": from_id, "to_segment": to_id}
                for from_id, to_id in edges
            ],
            "planned_shifts": result["planned_shifts"],
            "adopted_segments": [
                {
                    "planned_segment": item["planned_segment"],
                    "adopted_segment": item["tail_segment"],
                    "counted": item["counted"],
                    "on_time": item["on_time"],
                }
                for item in result["planned_shifts"]
            ],
            "pending_review": result["pending_review"],
            "matrices": result["matrices"],
        }

    def list_versions(self, batch_id: str) -> dict[str, Any]:
        with self._lock:
            batch = self._load_batch(batch_id)
            rows = self._conn.execute(
                "SELECT version, created_at, edge_count FROM versions"
                " WHERE batch_id = ? ORDER BY version",
                (batch_id,),
            ).fetchall()
        return {
            "batch_id": batch_id,
            "current_version": batch.current_version,
            "versions": [
                {
                    "version": row["version"],
                    "created_at": row["created_at"],
                    "edge_count": row["edge_count"],
                }
                for row in rows
            ],
        }


_DEFAULT_PATH = os.environ.get("TRANSFER_DB_PATH", "/data/transfer.db")
_store: TransferStore | None = None
_store_lock = threading.Lock()


def configure_store(path: str | Path) -> TransferStore:
    """替换全局存储（测试用临时库时调用）。"""
    global _store
    with _store_lock:
        if _store is not None:
            _store.close()
        _store = TransferStore(path)
        return _store


def get_store() -> TransferStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = TransferStore(_DEFAULT_PATH)
        return _store
