from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

MAX_CATEGORIES = 6
MAX_PERIODS = 2
MAX_SEGMENTS = 100_000

# 期别只允许这两个内部标识；解析层负责中英文别名归一。
PERIOD_BASELINE = "baseline"
PERIOD_CURRENT = "current"
PERIOD_LABELS = (PERIOD_BASELINE, PERIOD_CURRENT)


@dataclass(frozen=True)
class Segment:
    """一个段（计划班或备用段）。

    计划班额外带期别、线路类别下标、时段下标、准点截止时刻；
    备用段这些字段均为 None。末站实到时刻两类段都可缺报。
    """

    segment_id: str
    is_planned: bool
    actual_arrival: Optional[datetime]
    period: Optional[str] = None
    category_index: Optional[int] = None
    slot_index: Optional[int] = None
    on_time_deadline: Optional[datetime] = None


@dataclass(frozen=True)
class BatchDefinition:
    """建批时固定下来的批次定义（后续换报不可改）。"""

    batch_id: str
    categories: tuple[str, ...]
    slots: tuple[str, ...]
    period_labels: tuple[str, str]
    segments: dict[str, Segment]
    current_version: int = 1
