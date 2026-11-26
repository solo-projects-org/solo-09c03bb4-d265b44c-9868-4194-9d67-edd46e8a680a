from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.transfer.errors import (
    TransferConflictError,
    TransferNotFoundError,
    TransferRejectionError,
    TransferRequestError,
    TransferVersionError,
)
from app.transfer.graph import evaluate, validate_edges
from app.transfer.parsing import parse_batch_request, parse_replace_request
from app.transfer.store import TransferStore

# 带时区的时刻，保证同批时区写法一致。
T = {
    "p1_deadline": "2026-11-26T09:00:00+08:00",
    "p1_arrival": "2026-11-26T08:55:00+08:00",   # 自身准点
    "p1_late": "2026-11-26T09:10:00+08:00",      # 自身晚点
    "p2_deadline": "2026-11-26T18:00:00+08:00",
    "b1_early": "2026-11-26T08:50:00+08:00",     # 早于 p1 截止 -> 准点
    "b1_late": "2026-11-26T09:05:00+08:00",      # 晚于 p1 截止 -> 晚点
}


def base_payload() -> dict:
    return {
        "batch_id": "B1",
        "route_categories": ["干线", "支线"],
        "time_slots": ["早高峰", "晚高峰"],
        "planned_shifts": [
            {
                "segment_id": "P1",
                "period": "baseline",
                "route_category": 0,
                "time_slot": 0,
                "on_time_deadline": T["p1_deadline"],
                "actual_arrival": T["p1_late"],
            },
            {
                "segment_id": "P2",
                "period": "current",
                "route_category": 1,
                "time_slot": 1,
                "on_time_deadline": T["p2_deadline"],
                # 自身实到缺报
            },
        ],
        "backup_segments": [
            {"segment_id": "B1", "actual_arrival": T["b1_early"]},
            {"segment_id": "B2"},  # 备用段缺报
        ],
    }


class ParsingTests(unittest.TestCase):
    def test_parse_batch_minimal(self):
        batch = parse_batch_request(base_payload())
        self.assertEqual(batch.batch_id, "B1")
        self.assertEqual(len(batch.segments), 4)
        self.assertTrue(batch.segments["P1"].is_planned)
        self.assertFalse(batch.segments["B1"].is_planned)
        self.assertIsNone(batch.segments["P2"].actual_arrival)
        self.assertEqual(batch.segments["P1"].period, "baseline")

    def test_reject_more_than_six_categories(self):
        payload = base_payload()
        payload["route_categories"] = ["c1", "c2", "c3", "c4", "c5", "c6", "c7"]
        with self.assertRaises(TransferRequestError):
            parse_batch_request(payload)

    def test_reject_more_than_six_slots(self):
        payload = base_payload()
        payload["time_slots"] = [f"s{i}" for i in range(7)]
        with self.assertRaises(TransferRequestError):
            parse_batch_request(payload)

    def test_reject_duplicate_segment_id(self):
        payload = base_payload()
        payload["backup_segments"].append({"segment_id": "P1"})
        with self.assertRaises(TransferRequestError):
            parse_batch_request(payload)

    def test_reject_mixed_aware_naive(self):
        payload = base_payload()
        payload["backup_segments"].append(
            {"segment_id": "B9", "actual_arrival": "2026-11-26T08:50:00"}
        )
        with self.assertRaises(TransferRequestError):
            parse_batch_request(payload)

    def test_replace_request_parsing(self):
        version, edges = parse_replace_request(
            {"expected_version": 1, "connections": [["P1", "B1"], {"from": "P2", "to": "B2"}]}
        )
        self.assertEqual(version, 1)
        self.assertEqual(edges, [("P1", "B1"), ("P2", "B2")])

    def test_replace_request_bad_version(self):
        with self.assertRaises(TransferRequestError):
            parse_replace_request({"expected_version": 0, "connections": []})


class GraphEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.batch = parse_batch_request(base_payload())

    def test_initial_version_no_connections(self):
        result = evaluate(self.batch, [])
        # P1 自身晚点 -> 计 1 不准点；P2 自身缺报 -> 不计
        p1 = next(x for x in result["planned_shifts"] if x["planned_segment"] == "P1")
        p2 = next(x for x in result["planned_shifts"] if x["planned_segment"] == "P2")
        self.assertEqual(p1["tail_segment"], "P1")
        self.assertTrue(p1["counted"])
        self.assertFalse(p1["on_time"])
        self.assertEqual(p2["tail_segment"], "P2")
        self.assertFalse(p2["counted"])
        # 两个备用段都不在链内 -> 待核
        self.assertEqual(result["pending_review"], ["B1", "B2"])
        cell = result["matrices"]["baseline"][0][0]
        self.assertEqual(cell, {"counted": 1, "on_time": 0, "missing_tail": 0})
        cell2 = result["matrices"]["current"][1][1]
        self.assertEqual(cell2, {"counted": 0, "on_time": 0, "missing_tail": 1})

    def test_chain_tail_arrival_drives_counting(self):
        # P1 -> B1（B1 实到早于截止）：更正为准点
        result = evaluate(self.batch, [("P1", "B1")])
        p1 = next(x for x in result["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(p1["chain"], ["P1", "B1"])
        self.assertEqual(p1["tail_segment"], "B1")
        self.assertTrue(p1["counted"])
        self.assertTrue(p1["on_time"])
        self.assertEqual(result["matrices"]["baseline"][0][0]["on_time"], 1)
        # B1 已在链内，只剩 B2 待核
        self.assertEqual(result["pending_review"], ["B2"])

    def test_chain_tail_late_is_not_on_time(self):
        batch = self.batch
        result = evaluate(batch, [("P1", "B1")])
        # B1 预置的是早到；再构造一个晚到场景
        payload = base_payload()
        payload["backup_segments"][0]["actual_arrival"] = T["b1_late"]
        batch2 = parse_batch_request(payload)
        result2 = evaluate(batch2, [("P1", "B1")])
        p1 = next(x for x in result2["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertTrue(p1["counted"])
        self.assertFalse(p1["on_time"])

    def test_missing_tail_not_counted_and_backup_pending(self):
        # P2 -> B2，B2 缺报：不计；B1 仍待核
        result = evaluate(self.batch, [("P2", "B2")])
        p2 = next(x for x in result["planned_shifts"] if x["planned_segment"] == "P2")
        self.assertEqual(p2["tail_segment"], "B2")
        self.assertFalse(p2["counted"])
        self.assertEqual(result["matrices"]["current"][1][1]["missing_tail"], 1)
        self.assertEqual(result["pending_review"], ["B1"])

    def test_multi_hop_chain_uses_last_tail(self):
        # P1 -> B1 -> B2，链尾 B2 缺报 -> P1 不计；B1 被链覆盖
        result = evaluate(self.batch, [("P1", "B1"), ("B1", "B2")])
        p1 = next(x for x in result["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(p1["chain"], ["P1", "B1", "B2"])
        self.assertFalse(p1["counted"])
        self.assertEqual(result["pending_review"], [])

    def test_unknown_segment_rejected(self):
        with self.assertRaises(TransferRejectionError) as ctx:
            evaluate(self.batch, [("P1", "NOPE")])
        codes = {item["code"] for item in ctx.exception.rejections}
        self.assertIn("unknown_segment", codes)

    def test_cycle_rejected(self):
        with self.assertRaises(TransferRejectionError) as ctx:
            evaluate(self.batch, [("P1", "B1"), ("B1", "P1")])
        codes = {item["code"] for item in ctx.exception.rejections}
        self.assertIn("cycle", codes)
        # 计划班被接续也会同时退回
        self.assertIn("planned_segment_as_target", codes)

    def test_self_loop_rejected(self):
        with self.assertRaises(TransferRejectionError) as ctx:
            evaluate(self.batch, [("B1", "B1")])
        self.assertIn("cycle", {item["code"] for item in ctx.exception.rejections})

    def test_fork_rejected(self):
        with self.assertRaises(TransferRejectionError) as ctx:
            evaluate(self.batch, [("P1", "B1"), ("P1", "B2")])
        self.assertIn("fork", {item["code"] for item in ctx.exception.rejections})

    def test_merge_rejected(self):
        with self.assertRaises(TransferRejectionError) as ctx:
            evaluate(self.batch, [("P1", "B1"), ("B2", "B1")])
        self.assertIn("merge", {item["code"] for item in ctx.exception.rejections})

    def test_planned_as_target_rejected(self):
        with self.assertRaises(TransferRejectionError) as ctx:
            evaluate(self.batch, [("B1", "P2")])
        self.assertIn(
            "planned_segment_as_target",
            {item["code"] for item in ctx.exception.rejections},
        )

    def test_validate_edges_collects_multiple_problems(self):
        rejections = validate_edges(
            self.batch, [("P1", "X"), ("P1", "B1"), ("B2", "B1")]
        )
        codes = {item["code"] for item in rejections}
        # 未知段号 + 分叉 + 合流一次性列出
        self.assertEqual(codes, {"unknown_segment", "fork", "merge"})


class StoreVersioningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "transfer.db"
        self.store = TransferStore(self.db_path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _batch(self):
        return parse_batch_request(base_payload())

    def test_create_initial_version_and_replace(self):
        snapshot = self.store.create_batch(self._batch())
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(snapshot["current_version"], 1)
        self.assertEqual(snapshot["connections"], [])

        snap2 = self.store.replace_connections("B1", 1, [("P1", "B1")])
        self.assertEqual(snap2["version"], 2)
        self.assertEqual(snap2["current_version"], 2)
        p1 = next(x for x in snap2["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(p1["tail_segment"], "B1")
        self.assertTrue(p1["on_time"])

    def test_old_version_remains_fully_queryable(self):
        self.store.create_batch(self._batch())
        self.store.replace_connections("B1", 1, [("P1", "B1")])
        old = self.store.get_snapshot("B1", version=1)
        self.assertEqual(old["version"], 1)
        self.assertEqual(old["connections"], [])
        # 旧版仍是 P1 自身晚点的结果
        p1 = next(x for x in old["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(p1["tail_segment"], "P1")
        self.assertFalse(p1["on_time"])
        current = self.store.get_snapshot("B1")
        self.assertEqual(current["version"], 2)

    def test_stale_version_rejected_and_keeps_state(self):
        self.store.create_batch(self._batch())
        self.store.replace_connections("B1", 1, [("P1", "B1")])
        with self.assertRaises(TransferVersionError):
            self.store.replace_connections("B1", 1, [("P1", "B2")])
        # 原关系和结果不变
        snap = self.store.get_snapshot("B1")
        self.assertEqual(snap["version"], 2)
        self.assertEqual(
            snap["connections"],
            [{"from_segment": "P1", "to_segment": "B1"}],
        )

    def test_invalid_replace_keeps_old_version(self):
        self.store.create_batch(self._batch())
        with self.assertRaises(TransferRejectionError):
            self.store.replace_connections("B1", 1, [("P1", "MISSING")])
        snap = self.store.get_snapshot("B1")
        self.assertEqual(snap["version"], 1)
        self.assertEqual(snap["connections"], [])

    def test_duplicate_batch_id_conflict(self):
        self.store.create_batch(self._batch())
        with self.assertRaises(TransferConflictError):
            self.store.create_batch(self._batch())

    def test_unknown_batch_and_version(self):
        with self.assertRaises(TransferNotFoundError):
            self.store.get_snapshot("NOPE")
        self.store.create_batch(self._batch())
        with self.assertRaises(TransferNotFoundError):
            self.store.get_snapshot("B1", version=99)

    def test_persistence_across_connections(self):
        self.store.create_batch(self._batch())
        self.store.replace_connections("B1", 1, [("P1", "B1")])
        self.store.close()
        reopened = TransferStore(self.db_path)
        try:
            snap = reopened.get_snapshot("B1")
            self.assertEqual(snap["current_version"], 2)
            self.assertEqual(snap["pending_review"], ["B2"])
            versions = reopened.list_versions("B1")
            self.assertEqual([v["version"] for v in versions["versions"]], [1, 2])
        finally:
            reopened.close()

    def test_create_write_failure_rolls_back(self):
        original_insert_version = self.store._insert_version

        def failing_insert(conn, batch_id, version, edges, result):
            if version == 1:
                import sqlite3

                raise sqlite3.OperationalError("simulated disk I/O error")
            return original_insert_version(conn, batch_id, version, edges, result)

        self.store._insert_version = failing_insert  # type: ignore[method-assign]
        from app.transfer.errors import TransferStoreError

        with self.assertRaises(TransferStoreError):
            self.store.create_batch(self._batch())
        self.store._insert_version = original_insert_version  # type: ignore[method-assign]

        # 回滚后库里没有该批，重新建批成功且仍从 version=1 开始。
        with self.assertRaises(TransferNotFoundError):
            self.store.get_snapshot("B1")
        snapshot = self.store.create_batch(self._batch())
        self.assertEqual(snapshot["version"], 1)

    def test_replace_write_failure_keeps_old_relation(self):
        self.store.create_batch(self._batch())
        original_insert_version = self.store._insert_version

        def failing_insert(conn, batch_id, version, edges, result):
            if version == 2:
                import sqlite3

                raise sqlite3.OperationalError("simulated disk I/O error")
            return original_insert_version(conn, batch_id, version, edges, result)

        self.store._insert_version = failing_insert  # type: ignore[method-assign]
        from app.transfer.errors import TransferStoreError

        with self.assertRaises(TransferStoreError):
            self.store.replace_connections("B1", 1, [("P1", "B1")])
        self.store._insert_version = original_insert_version  # type: ignore[method-assign]

        snap = self.store.get_snapshot("B1")
        self.assertEqual(snap["current_version"], 1)
        self.assertEqual(snap["connections"], [])
        # 修复后同一版号可正常再次提交
        snap2 = self.store.replace_connections("B1", 1, [("P1", "B1")])
        self.assertEqual(snap2["version"], 2)


if __name__ == "__main__":
    unittest.main()
