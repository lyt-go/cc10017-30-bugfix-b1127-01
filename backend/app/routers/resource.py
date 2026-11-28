"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for
from app.services.coordinates import csv_safe_value
from app.services.endpoint_delivery import delivery_ledger

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    columns = ["id", *service.LIST_FIELDS, "status"]
    numeric_fields = set(service.NUMERIC_FIELDS)
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            csv_safe_value(value, numeric=column in numeric_fields)
            for column, value in zip(columns, values)
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}/delivery", response_model=dict)
def get_delivery(module: str, entry_id: int) -> dict[str, Any]:
    """端点坐标交付表及其回执；生成中断后仍可查到上一笔实际交付的坐标。"""
    service = require_service(module)
    reader = getattr(service, "delivery_receipts", None)
    if reader is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY}没有端点坐标交付表")
    payload = reader(entry_id)
    if payload is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return payload


@router.get("/{module}/{entry_id}/delivery/export")
def export_delivery(module: str, entry_id: int) -> StreamingResponse:
    """导出端点坐标交付表 CSV；列名与顺序固定。"""
    service = require_service(module)
    reader = getattr(service, "delivery_receipts", None)
    if reader is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY}没有端点坐标交付表")
    payload = reader(entry_id)
    if payload is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")

    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(delivery_ledger.RECEIPT_CSV_COLUMNS)
    for receipt in payload.get("回执", []):
        for row in delivery_ledger.receipt_rows_for_csv(receipt):
            writer.writerow(row)
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}-{entry_id}-delivery.csv"'},
    )


@router.post("/{module}/{entry_id}/delivery", response_model=ActionResult)
def regenerate_delivery(module: str, entry_id: int) -> ActionResult:
    """重试生成端点坐标交付表；已实际交付成功的端点坐标沿用。"""
    service = require_service(module)
    redeliver = getattr(service, "redeliver", None)
    if redeliver is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY}没有端点坐标交付表")
    payload, message = redeliver(entry_id)
    return ActionResult(ok=payload is not None, message=message, entry=payload)


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    entry, message = service.run_action(entry_id, payload.action.strip())
    return ActionResult(ok=entry is not None, message=message, entry=entry)
