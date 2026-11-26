from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .errors import TransferRequestError
from . import service

router = APIRouter(prefix="/api/v1/transfer-batches")


async def _json_body(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception as exc:
        raise TransferRequestError("请求体不是合法的 JSON 对象。") from exc
    if not isinstance(payload, dict):
        raise TransferRequestError("请求体必须是 JSON 对象。")
    return payload


@router.post("", summary="建批：登记两期计划班和备用段（初版无接续）")
@router.post("/", include_in_schema=False)
async def create_batch(request: Request) -> JSONResponse:
    payload = await _json_body(request)
    snapshot = service.create_batch(payload)
    return JSONResponse(status_code=201, content={"status": "ok", **snapshot})


@router.put("/{batch_id}/connections", summary="整表换报接续关系（带所见版号）")
@router.post("/{batch_id}/connections", include_in_schema=False)
async def replace_connections(batch_id: str, request: Request) -> JSONResponse:
    payload = await _json_body(request)
    snapshot = service.replace_connections(batch_id, payload)
    return JSONResponse(status_code=200, content={"status": "ok", **snapshot})


@router.get("/{batch_id}", summary="取数：返回指定版（默认当前版）的完整快照")
async def get_batch(batch_id: str, version: int | None = None) -> JSONResponse:
    snapshot = service.get_snapshot(batch_id, version)
    return JSONResponse(status_code=200, content={"status": "ok", **snapshot})


@router.get("/{batch_id}/versions", summary="列出批次的全部历史版号")
async def list_versions(batch_id: str) -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok", **service.list_versions(batch_id)})
