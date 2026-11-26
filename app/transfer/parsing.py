from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .errors import TransferRequestError
from .models import (
    MAX_CATEGORIES,
    MAX_SEGMENTS,
    PERIOD_BASELINE,
    PERIOD_CURRENT,
    BatchDefinition,
    Segment,
)


def norm_key(key: Any) -> str:
    if not isinstance(key, str):
        return str(key)
    return re.sub(r"[\s_\-]+", "", key).lower()


def _lookup(obj: dict[str, Any], aliases: list[str]) -> tuple[bool, Any]:
    normalized = {norm_key(k): v for k, v in obj.items()}
    for alias in aliases:
        key = norm_key(alias)
        if key in normalized:
            return True, normalized[key]
    return False, None


def _get(obj: dict[str, Any], aliases: list[str], description: str, required: bool = True) -> Any:
    found, value = _lookup(obj, aliases)
    if not found or value is None:
        if required:
            raise TransferRequestError(
                f"缺少必填字段：{description}",
                [{"code": "missing_field", "aliases": aliases}],
            )
        return None
    return value


def _parse_datetime(value: Any, description: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        # 接受末尾 Z 的 UTC 表示。
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise TransferRequestError(
                f"{description}不是合法的 ISO 8601 时刻：{value!r}",
                [{"code": "invalid_datetime", "field": description, "value": value}],
            ) from exc
    else:
        raise TransferRequestError(
            f"{description}必须是 ISO 8601 字符串。",
            [{"code": "invalid_datetime", "field": description, "value": value}],
        )
    return parsed


def _parse_label_list(value: Any, description: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise TransferRequestError(
            f"{description}必须是非空字符串数组。",
            [{"code": "invalid_labels", "value": value}],
        )
    labels: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise TransferRequestError(
                f"{description}的每一项都必须是非空字符串。",
                [{"code": "invalid_label", "item": item}],
            )
        labels.append(item.strip())
    if len(labels) > MAX_CATEGORIES:
        raise TransferRequestError(
            f"{description}至多 {MAX_CATEGORIES} 类，实际 {len(labels)} 类。",
            [{"code": "too_many_labels", "actual": len(labels), "max": MAX_CATEGORIES}],
        )
    if len(set(labels)) != len(labels):
        raise TransferRequestError(
            f"{description}不允许重复。",
            [{"code": "duplicate_label", "labels": labels}],
        )
    return labels


_PERIOD_ALIASES = {
    norm_key("baseline"): PERIOD_BASELINE,
    norm_key("base"): PERIOD_BASELINE,
    norm_key("period_0"): PERIOD_BASELINE,
    norm_key("基期"): PERIOD_BASELINE,
    norm_key("第一期"): PERIOD_BASELINE,
    norm_key("current"): PERIOD_CURRENT,
    norm_key("report"): PERIOD_CURRENT,
    norm_key("period_1"): PERIOD_CURRENT,
    norm_key("本期"): PERIOD_CURRENT,
    norm_key("第二期"): PERIOD_CURRENT,
}


def _parse_period(value: Any) -> str:
    if isinstance(value, bool):
        pass
    elif isinstance(value, int) and value in (0, 1):
        return PERIOD_BASELINE if value == 0 else PERIOD_CURRENT
    elif isinstance(value, str):
        key = norm_key(value)
        if key in _PERIOD_ALIASES:
            return _PERIOD_ALIASES[key]
    raise TransferRequestError(
        f"期别只能是 baseline/current（或基期/本期、0/1），收到：{value!r}",
        [{"code": "invalid_period", "value": value}],
    )


def _parse_dimension_ref(
    value: Any, labels: list[str], kind: str
) -> int:
    if isinstance(value, bool):
        raise TransferRequestError(f"{kind}不能是布尔值。", [{"value": value}])
    if isinstance(value, int):
        index = value
    elif isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
        index = int(value.strip())
    elif isinstance(value, str) and value.strip() in labels:
        return labels.index(value.strip())
    else:
        raise TransferRequestError(
            f"{kind}必须是 0 基下标或已登记的标签。",
            [{"code": "invalid_dimension_ref", "value": value, "kind": kind}],
        )
    if not 0 <= index < len(labels):
        raise TransferRequestError(
            f"{kind}下标超出范围 0..{len(labels) - 1}。",
            [{"code": "dimension_out_of_range", "value": value, "kind": kind}],
        )
    return index


def _parse_segment_id(record: Any) -> str:
    if not isinstance(record, dict):
        raise TransferRequestError(
            "段记录必须是对象。", [{"code": "invalid_segment_record", "record": record}]
        )
    seg_id = _get(
        record,
        ["segment_id", "id", "segment", "seg_id", "segment_no", "段号", "编号"],
        "segment_id（段唯一编号）",
    )
    if not isinstance(seg_id, str) or not seg_id.strip():
        raise TransferRequestError(
            "段唯一编号必须是非空字符串。",
            [{"code": "invalid_segment_id", "value": seg_id}],
        )
    return seg_id.strip()


def parse_batch_request(payload: Any) -> BatchDefinition:
    if not isinstance(payload, dict):
        raise TransferRequestError("请求体必须是 JSON 对象。", [{"code": "invalid_body"}])

    batch_id = _get(
        payload,
        ["batch_id", "id", "batch", "batch_no", "batch_code", "批编号", "批次号"],
        "batch_id（批编号）",
    )
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise TransferRequestError(
            "批编号必须是非空字符串。", [{"code": "invalid_batch_id", "value": batch_id}]
        )
    batch_id = batch_id.strip()

    categories = _parse_label_list(
        _get(
            payload,
            [
                "route_categories",
                "route_category",
                "categories",
                "line_categories",
                "lines",
                "线路类别",
            ],
            "route_categories（线路类别，至多 6 类）",
        ),
        "线路类别",
    )
    slots = _parse_label_list(
        _get(
            payload,
            ["time_slots", "time_slot", "slots", "periods", "time_periods", "时段", "计划时段"],
            "time_slots（计划时段，至多 6 类）",
        ),
        "计划时段",
    )

    period_labels = ["基期", "本期"]
    raw_period_labels = _get(
        payload, ["period_labels", "period_names", "期别标签"], "period_labels", required=False
    )
    if raw_period_labels is not None:
        if not isinstance(raw_period_labels, dict):
            raise TransferRequestError(
                "period_labels 必须是对象。", [{"value": raw_period_labels}]
            )
        for key, target in (
            (["baseline", "base", "基期"], 0),
            (["current", "report", "本期"], 1),
        ):
            found, value = _lookup(raw_period_labels, key)
            if found:
                if not isinstance(value, str) or not value.strip():
                    raise TransferRequestError(
                        "期别标签必须是非空字符串。", [{"value": value}]
                    )
                period_labels[target] = value.strip()

    planned_raw = _get(
        payload,
        [
            "planned_shifts",
            "planned",
            "planned_segments",
            "scheduled_shifts",
            "计划班",
            "计划班次",
        ],
        "planned_shifts（计划班）",
    )
    backup_raw = _get(
        payload,
        [
            "backup_segments",
            "backups",
            "backup",
            "spare_segments",
            "备用段",
        ],
        "backup_segments（备用段）",
        required=False,
    ) or []
    if not isinstance(planned_raw, list) or not planned_raw:
        raise TransferRequestError(
            "planned_shifts 必须是非空数组。", [{"code": "invalid_planned_shifts"}]
        )
    if not isinstance(backup_raw, list):
        raise TransferRequestError(
            "backup_segments 必须是数组。", [{"code": "invalid_backup_segments"}]
        )
    if len(planned_raw) + len(backup_raw) > MAX_SEGMENTS:
        raise TransferRequestError(
            f"段总数不能超过 {MAX_SEGMENTS}。",
            [{"code": "too_many_segments", "max": MAX_SEGMENTS}],
        )

    segments: dict[str, Segment] = {}
    awareness: bool | None = None

    def _check_awareness(dt: datetime | None, description: str) -> None:
        nonlocal awareness
        if dt is None:
            return
        aware = dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None
        if awareness is None:
            awareness = aware
        elif awareness != aware:
            raise TransferRequestError(
                f"{description}的时区写法与批内其他时刻不一致：带时区与不带时区不能混用。",
                [{"code": "timezone_mixed", "field": description}],
            )

    def _register(seg: Segment) -> None:
        if seg.segment_id in segments:
            raise TransferRequestError(
                f"段号 {seg.segment_id} 重复登记。",
                [{"code": "duplicate_segment_id", "segment_id": seg.segment_id}],
            )
        segments[seg.segment_id] = seg

    for record in planned_raw:
        seg_id = _parse_segment_id(record)
        period = _parse_period(
            _get(record, ["period", "period_type", "phase", "期别"], "期别")
        )
        category_index = _parse_dimension_ref(
            _get(
                record,
                [
                    "route_category",
                    "category",
                    "category_index",
                    "line_category",
                    "route",
                    "线路类别",
                ],
                "线路类别",
            ),
            categories,
            "线路类别",
        )
        slot_index = _parse_dimension_ref(
            _get(
                record,
                ["time_slot", "slot", "slot_index", "time_period", "时段"],
                "计划时段",
            ),
            slots,
            "计划时段",
        )
        deadline = _parse_datetime(
            _get(
                record,
                [
                    "on_time_deadline",
                    "deadline",
                    "on_time_cutoff",
                    "cutoff",
                    "准点截止时刻",
                    "截止时刻",
                ],
                "准点截止时刻",
            ),
            "准点截止时刻",
        )
        if deadline is None:
            raise TransferRequestError(
                f"计划班 {seg_id} 必须登记准点截止时刻。",
                [{"code": "missing_deadline", "segment_id": seg_id}],
            )
        arrival = _parse_datetime(
            _get(
                record,
                [
                    "actual_arrival",
                    "arrival",
                    "actual_time",
                    "末站实到",
                    "末站实到时刻",
                    "实到时刻",
                ],
                "末站实到时刻",
                required=False,
            ),
            "末站实到时刻",
        )
        _check_awareness(deadline, f"计划班 {seg_id} 的准点截止时刻")
        _check_awareness(arrival, f"计划班 {seg_id} 的末站实到时刻")
        _register(
            Segment(
                segment_id=seg_id,
                is_planned=True,
                actual_arrival=arrival,
                period=period,
                category_index=category_index,
                slot_index=slot_index,
                on_time_deadline=deadline,
            )
        )

    for record in backup_raw:
        seg_id = _parse_segment_id(record)
        arrival = _parse_datetime(
            _get(
                record,
                [
                    "actual_arrival",
                    "arrival",
                    "actual_time",
                    "末站实到",
                    "末站实到时刻",
                    "实到时刻",
                ],
                "末站实到时刻",
                required=False,
            ),
            "末站实到时刻",
        )
        _check_awareness(arrival, f"备用段 {seg_id} 的末站实到时刻")
        _register(
            Segment(
                segment_id=seg_id,
                is_planned=False,
                actual_arrival=arrival,
            )
        )

    return BatchDefinition(
        batch_id=batch_id,
        categories=tuple(categories),
        slots=tuple(slots),
        period_labels=(period_labels[0], period_labels[1]),
        segments=segments,
    )


def parse_replace_request(payload: Any) -> tuple[int, list[tuple[str, str]]]:
    """解析换报请求，返回 (所见版号, 边列表)。结构合法性在 graph 层校验。"""
    if not isinstance(payload, dict):
        raise TransferRequestError("请求体必须是 JSON 对象。", [{"code": "invalid_body"}])

    expected_raw = _get(
        payload,
        [
            "expected_version",
            "base_version",
            "seen_version",
            "version",
            "所见版号",
            "版号",
        ],
        "expected_version（所见版号）",
    )
    if isinstance(expected_raw, bool) or not isinstance(expected_raw, int) or expected_raw < 1:
        raise TransferRequestError(
            "所见版号必须是不小于 1 的整数。",
            [{"code": "invalid_version", "value": expected_raw}],
        )

    raw_edges = _get(
        payload,
        [
            "connections",
            "connection_edges",
            "edges",
            "links",
            "接续关系",
            "接续",
        ],
        "connections（接续关系整表）",
    )
    if not isinstance(raw_edges, list):
        raise TransferRequestError(
            "connections 必须是数组（整表换报，空数组表示无接续）。",
            [{"code": "invalid_connections"}],
        )
    if len(raw_edges) > MAX_SEGMENTS:
        raise TransferRequestError(
            f"接续边数量不能超过 {MAX_SEGMENTS}。",
            [{"code": "too_many_edges", "max": MAX_SEGMENTS}],
        )

    edges: list[tuple[str, str]] = []
    for index, item in enumerate(raw_edges):
        if isinstance(item, (list, tuple)) and len(item) == 2:
            from_id, to_id = item
        elif isinstance(item, dict):
            from_id = _get(
                item,
                ["from_segment", "from", "source", "source_segment", "起点", "前段"],
                "接续起点",
            )
            to_id = _get(
                item,
                ["to_segment", "to", "target", "target_segment", "终点", "后段"],
                "接续终点",
            )
        else:
            raise TransferRequestError(
                "接续边必须是 [起点段号, 终点段号] 或对象。",
                [{"code": "invalid_edge", "index": index, "edge": item}],
            )
        if not isinstance(from_id, str) or not isinstance(to_id, str) or not from_id.strip() or not to_id.strip():
            raise TransferRequestError(
                "接续边两端段号都必须是非空字符串。",
                [{"code": "invalid_edge_endpoint", "index": index, "edge": item}],
            )
        edges.append((from_id.strip(), to_id.strip()))

    return expected_raw, edges
