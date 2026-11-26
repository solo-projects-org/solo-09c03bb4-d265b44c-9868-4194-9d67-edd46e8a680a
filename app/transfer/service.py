from __future__ import annotations

from typing import Any

from .parsing import parse_batch_request, parse_replace_request
from .store import TransferStore, configure_store, get_store

__all__ = [
    "configure_store",
    "create_batch",
    "get_snapshot",
    "get_store",
    "list_versions",
    "replace_connections",
]


def create_batch(payload: Any, store: TransferStore | None = None) -> dict[str, Any]:
    store = store or get_store()
    batch = parse_batch_request(payload)
    return store.create_batch(batch)


def replace_connections(
    batch_id: str,
    payload: Any,
    store: TransferStore | None = None,
) -> dict[str, Any]:
    store = store or get_store()
    expected_version, edges = parse_replace_request(payload)
    return store.replace_connections(batch_id, expected_version, edges)


def get_snapshot(
    batch_id: str,
    version: int | None = None,
    store: TransferStore | None = None,
) -> dict[str, Any]:
    store = store or get_store()
    return store.get_snapshot(batch_id, version)


def list_versions(batch_id: str, store: TransferStore | None = None) -> dict[str, Any]:
    store = store or get_store()
    return store.list_versions(batch_id)
