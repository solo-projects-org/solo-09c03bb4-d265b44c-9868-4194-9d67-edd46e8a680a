from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from .errors import TransferRejectionError
from .models import BatchDefinition, PERIOD_BASELINE, PERIOD_CURRENT, Segment


def validate_edges(
    batch: BatchDefinition, edges: list[tuple[str, str]]
) -> list[dict[str, Any]]:
    """整表校验接续关系。

    合法结构要求：
      1. 边两端都必须引用本批已登记的段号；
      2. 每个段至多作为一个边的起点（分叉退回、重复边退回）；
      3. 每个段至多作为一个边的终点（合流退回）；
      4. 计划班不能作为任何边的终点（不能把计划班接到别段之后）；
      5. 全表不允许成环。
    """
    rejections: list[dict[str, Any]] = []
    segments = batch.segments
    planned_ids = {sid for sid, seg in segments.items() if seg.is_planned}

    out_count: Counter[str] = Counter()
    in_count: Counter[str] = Counter()
    normalized: list[tuple[str, str]] = []

    for index, (from_id, to_id) in enumerate(edges):
        edge_ref = {"index": index, "from_segment": from_id, "to_segment": to_id}
        if from_id not in segments:
            rejections.append({"code": "unknown_segment", "endpoint": "from", **edge_ref})
        if to_id not in segments:
            rejections.append({"code": "unknown_segment", "endpoint": "to", **edge_ref})
        if from_id == to_id and from_id in segments:
            rejections.append({"code": "cycle", **edge_ref})
        normalized.append((from_id, to_id))
        out_count[from_id] += 1
        in_count[to_id] += 1

    # 分叉：同一起点出现多次。
    for seg_id, count in sorted(out_count.items()):
        if count > 1:
            rejections.append({"code": "fork", "segment": seg_id, "out_degree": count})

    # 合流：同一终点被多次指向。
    for seg_id, count in sorted(in_count.items()):
        if count > 1:
            rejections.append({"code": "merge", "segment": seg_id, "in_degree": count})

    # 计划班不允许被接到别段之后。
    for seg_id in sorted(planned_ids):
        if in_count.get(seg_id, 0) > 0:
            rejections.append(
                {
                    "code": "planned_segment_as_target",
                    "segment": seg_id,
                    "message": "计划班只能作为接续链链首，不能接到别段之后。",
                }
            )

    # 成环检测：只对段号全部已知的边做（未知段号已单独退回）。
    next_of: dict[str, str] = {}
    for from_id, to_id in normalized:
        if from_id in segments and to_id in segments:
            next_of[from_id] = to_id

    visiting: set[str] = set()
    for start in sorted(segments):
        if start in visiting or start not in next_of:
            continue
        path: list[str] = []
        position: dict[str, int] = {}
        node = start
        while node in next_of and node not in visiting:
            if node in position:
                cycle = path[position[node]:] + [node]
                rejections.append(
                    {
                        "code": "cycle",
                        "cycle": cycle,
                        "message": "接续关系存在成环：" + " -> ".join(cycle),
                    }
                )
                break
            position[node] = len(path)
            path.append(node)
            node = next_of[node]
        visiting.update(path)

    return rejections


def _empty_matrix(m: int, n: int) -> list[list[dict[str, int]]]:
    return [
        [{"counted": 0, "on_time": 0, "missing_tail": 0} for _ in range(n)]
        for _ in range(m)
    ]


def evaluate(
    batch: BatchDefinition, edges: list[tuple[str, str]]
) -> dict[str, Any]:
    """依据一版接续关系计算链尾归并结果。

    每个计划班沿接续链走到链尾：
      - 链尾末站实到有报：在该计划班的原计划格计 1 次，
        实到不晚于该计划班准点截止时刻计准点 1 次；
      - 链尾缺报：不计（missing_tail 记录用于解释分母缺口）；
      - 链尾若就是计划班自身（无接续），同样按自身实到判定。
    不在任何计划班接续链内的备用段列入 pending_review（待核）。
    """
    rejections = validate_edges(batch, edges)
    if rejections:
        raise TransferRejectionError(
            "接续关系整表校验未通过，本次换报退回，沿用原关系和结果。",
            rejections,
            batch.current_version,
        )

    segments = batch.segments
    next_of: dict[str, str] = dict(edges)

    m = len(batch.categories)
    n = len(batch.slots)
    matrices = {
        PERIOD_BASELINE: _empty_matrix(m, n),
        PERIOD_CURRENT: _empty_matrix(m, n),
    }

    reachable: set[str] = set()
    planned_results: list[dict[str, Any]] = []

    planned_segments = [
        seg for seg in segments.values() if seg.is_planned
    ]
    planned_segments.sort(key=lambda seg: seg.segment_id)

    for head in planned_segments:
        chain: list[str] = [head.segment_id]
        node = head.segment_id
        while node in next_of:
            node = next_of[node]
            chain.append(node)
        reachable.update(chain)

        tail: Segment = segments[chain[-1]]
        tail_arrival = tail.actual_arrival
        counted = tail_arrival is not None
        on_time = False
        if counted:
            assert tail_arrival is not None and head.on_time_deadline is not None
            on_time = tail_arrival <= head.on_time_deadline

        assert head.period is not None
        assert head.category_index is not None
        assert head.slot_index is not None
        cell = matrices[head.period][head.category_index][head.slot_index]
        if counted:
            cell["counted"] += 1
            if on_time:
                cell["on_time"] += 1
        else:
            cell["missing_tail"] += 1

        planned_results.append(
            {
                "planned_segment": head.segment_id,
                "period": head.period,
                "category_index": head.category_index,
                "category": batch.categories[head.category_index],
                "slot_index": head.slot_index,
                "slot": batch.slots[head.slot_index],
                "chain": chain,
                "tail_segment": tail.segment_id,
                "tail_actual_arrival": _iso(tail_arrival),
                "counted": counted,
                "on_time": on_time,
                "on_time_deadline": _iso(head.on_time_deadline),
            }
        )

    pending_review = sorted(
        seg_id
        for seg_id, seg in segments.items()
        if not seg.is_planned and seg_id not in reachable
    )

    return {
        "planned_shifts": planned_results,
        "pending_review": pending_review,
        "matrices": {
            PERIOD_BASELINE: matrices[PERIOD_BASELINE],
            PERIOD_CURRENT: matrices[PERIOD_CURRENT],
        },
    }


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()
