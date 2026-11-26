from __future__ import annotations

import tempfile
import unittest
import uuid
from pathlib import Path

try:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.transfer import configure_store

    _CLIENT = TestClient(app)
except Exception:  # pragma: no cover - 依赖在 Docker/CI 中安装
    TestClient = None
    _CLIENT = None


CREATE_PAYLOAD = {
    "route_categories": ["干线", "支线"],
    "time_slots": ["早高峰", "晚高峰"],
    "planned_shifts": [
        {
            "segment_id": "P1",
            "period": "baseline",
            "route_category": 0,
            "time_slot": 0,
            "on_time_deadline": "2026-11-26T09:00:00+08:00",
            "actual_arrival": "2026-11-26T09:10:00+08:00",
        },
        {
            "segment_id": "P2",
            "period": "current",
            "route_category": 1,
            "time_slot": 1,
            "on_time_deadline": "2026-11-26T18:00:00+08:00",
        },
    ],
    "backup_segments": [
        {"segment_id": "B1", "actual_arrival": "2026-11-26T08:50:00+08:00"},
        {"segment_id": "B2"},
    ],
}


@unittest.skipIf(_CLIENT is None, "FastAPI test dependencies are not installed")
class TransferApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        configure_store(Path(cls.tmp.name) / "transfer_api.db")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _create(self, batch_id: str | None = None) -> dict:
        payload = dict(CREATE_PAYLOAD)
        payload["batch_id"] = batch_id or f"B-{uuid.uuid4().hex[:8]}"
        response = _CLIENT.post("/api/v1/transfer-batches", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["version"], 1)
        return body

    def test_health_still_works(self):
        response = _CLIENT.get("/health")
        self.assertEqual(response.status_code, 200)

    def test_create_batch_initial_snapshot(self):
        body = self._create()
        self.assertEqual(body["connections"], [])
        self.assertEqual(body["pending_review"], ["B1", "B2"])
        p1 = next(x for x in body["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(p1["tail_segment"], "P1")
        self.assertFalse(p1["on_time"])  # 自身晚点
        adopted = {x["planned_segment"]: x for x in body["adopted_segments"]}
        self.assertEqual(adopted["P1"]["adopted_segment"], "P1")
        self.assertFalse(adopted["P2"]["counted"])  # 缺报不计
        # 两期矩阵都可直接用于原核算
        self.assertEqual(body["matrices"]["baseline"][0][0]["counted"], 1)
        self.assertEqual(body["matrices"]["current"][1][1]["missing_tail"], 1)

    def test_replace_correction_and_old_version_query(self):
        created = self._create()
        batch_id = created["batch_id"]

        # 换报：P1 -> B1（B1 早到，更正为准点），P2 -> B2（B2 缺报，仍不计）
        response = _CLIENT.put(
            f"/api/v1/transfer-batches/{batch_id}/connections",
            json={"expected_version": 1, "connections": [["P1", "B1"], ["P2", "B2"]]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["version"], 2)
        p1 = next(x for x in body["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(p1["tail_segment"], "B1")
        self.assertTrue(p1["on_time"])
        self.assertEqual(body["pending_review"], [])
        self.assertEqual(body["matrices"]["baseline"][0][0]["on_time"], 1)

        # 换报期间旧版仍可完整查询
        old = _CLIENT.get(f"/api/v1/transfer-batches/{batch_id}?version=1").json()
        self.assertEqual(old["version"], 1)
        self.assertEqual(old["connections"], [])
        old_p1 = next(x for x in old["planned_shifts"] if x["planned_segment"] == "P1")
        self.assertEqual(old_p1["tail_segment"], "P1")
        self.assertFalse(old_p1["on_time"])

        versions = _CLIENT.get(f"/api/v1/transfer-batches/{batch_id}/versions").json()
        self.assertEqual([v["version"] for v in versions["versions"]], [1, 2])

    def test_rejection_unknown_segment_keeps_old_relation(self):
        created = self._create()
        batch_id = created["batch_id"]
        response = _CLIENT.put(
            f"/api/v1/transfer-batches/{batch_id}/connections",
            json={"expected_version": 1, "connections": [["P1", "GHOST"]]},
        )
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertEqual(body["status"], "connection_rejected")
        self.assertIn("unknown_segment", {d["code"] for d in body["rejections"]})
        self.assertEqual(body["current_version"], 1)
        # 原关系和结果沿用
        snap = _CLIENT.get(f"/api/v1/transfer-batches/{batch_id}").json()
        self.assertEqual(snap["version"], 1)
        self.assertEqual(snap["connections"], [])

    def test_rejection_cycle_fork_merge_and_planned_target(self):
        created = self._create()
        batch_id = created["batch_id"]
        cases = [
            [["P1", "B1"], ["B1", "P1"]],          # 成环 + 计划班被接续
            [["P1", "B1"], ["P1", "B2"]],          # 分叉
            [["P1", "B1"], ["B2", "B1"]],          # 合流
            [["B1", "P2"]],                        # 计划班接到别段后
        ]
        for edges in cases:
            response = _CLIENT.put(
                f"/api/v1/transfer-batches/{batch_id}/connections",
                json={"expected_version": 1, "connections": edges},
            )
            self.assertEqual(response.status_code, 409, edges)
            self.assertEqual(response.json()["status"], "connection_rejected")
        # 一次都没换成功
        snap = _CLIENT.get(f"/api/v1/transfer-batches/{batch_id}").json()
        self.assertEqual(snap["version"], 1)

    def test_stale_version_is_rejected(self):
        created = self._create()
        batch_id = created["batch_id"]
        ok = _CLIENT.put(
            f"/api/v1/transfer-batches/{batch_id}/connections",
            json={"expected_version": 1, "connections": [["P1", "B1"]]},
        )
        self.assertEqual(ok.status_code, 200)
        stale = _CLIENT.put(
            f"/api/v1/transfer-batches/{batch_id}/connections",
            json={"expected_version": 1, "connections": [["P1", "B2"]]},
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["status"], "version_conflict")
        snap = _CLIENT.get(f"/api/v1/transfer-batches/{batch_id}").json()
        self.assertEqual(snap["version"], 2)
        self.assertEqual(
            snap["connections"], [{"from_segment": "P1", "to_segment": "B1"}]
        )

    def test_invalid_request_returns_422(self):
        # 缺少必填的 planned_shifts
        response = _CLIENT.post(
            "/api/v1/transfer-batches",
            json={"batch_id": "X", "route_categories": ["a"], "time_slots": ["b"]},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["status"], "invalid_request")

        # 版号非法
        created = self._create()
        response = _CLIENT.put(
            f"/api/v1/transfer-batches/{created['batch_id']}/connections",
            json={"expected_version": 0, "connections": []},
        )
        self.assertEqual(response.status_code, 422)

    def test_unknown_batch_returns_404(self):
        response = _CLIENT.get("/api/v1/transfer-batches/no-such-batch")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["status"], "batch_not_found")

    def test_duplicate_batch_returns_409(self):
        created = self._create()
        payload = dict(CREATE_PAYLOAD)
        payload["batch_id"] = created["batch_id"]
        response = _CLIENT.post("/api/v1/transfer-batches", json=payload)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["status"], "transfer_conflict")


if __name__ == "__main__":
    unittest.main()
