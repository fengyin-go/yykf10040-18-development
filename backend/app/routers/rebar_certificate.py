"""钢筋证书导入回执与 G8 分项核证专用接口。

路由保持薄层：请求解析后全部交给 RebarCertificateService，
业务状态和幂等规则不写在路由层。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from app.services.rebar_certificate import WorkflowError, service

router = APIRouter(prefix="/api/rebar-certificates", tags=["钢筋证书工作流"])


def _call(fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        result = fn(*args, **kwargs)
    except WorkflowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    if isinstance(result, dict):
        result.setdefault("ok", True)
    return result


@router.get("/snapshot")
def workflow_snapshot() -> dict[str, Any]:
    return _call(service.workflow_snapshot)


@router.get("/receipts")
def list_receipts() -> dict[str, Any]:
    return {"ok": True, "items": _call(service.list_receipts), "total": len(service.list_receipts())}


@router.get("/receipts/{receipt_no}")
def get_receipt(receipt_no: str) -> dict[str, Any]:
    return _call(service.receipt_view, receipt_no)


@router.post("/imports")
def import_certificate_file(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return _call(service.import_file, payload)


@router.get("/reports")
def list_reports(
    furnace_batch: str | None = None,
    list_code: str | None = None,
    item: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    items = _call(
        service.list_reports,
        furnace_batch=furnace_batch,
        list_code=list_code,
        item=item,
        status=status,
    )
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/reports/{report_id}")
def get_report(report_id: str) -> dict[str, Any]:
    return {"ok": True, "item": _call(service.report_view, report_id)}


@router.post("/reports/{report_id}/void")
def void_report(report_id: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    return _call(service.void_report, report_id, payload)


@router.post("/reports/{report_id}/archive-counterpart")
def archive_counterpart(
    report_id: str, payload: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    return _call(service.archive_counterpart, report_id, payload)


@router.get("/review-tasks")
def list_review_tasks() -> dict[str, Any]:
    items = _call(service.list_review_tasks)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/g8")
def create_g8(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return _call(service.create_g8, payload)


@router.get("/g8/{g8_no}")
def get_g8(g8_no: str) -> dict[str, Any]:
    return {"ok": True, "item": _call(service.g8_view, g8_no)}


@router.post("/g8/{g8_no}/evidence")
def register_g8_evidence(g8_no: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return _call(service.register_evidence, g8_no, payload)


@router.post("/g8/{g8_no}/return-missing")
def return_g8_missing(g8_no: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    return _call(service.return_missing, g8_no, payload)


@router.post("/g8/{g8_no}/sign")
def sign_g8(g8_no: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    return _call(service.sign_g8, g8_no, payload)


@router.get("/g8/{g8_no}/sign-receipt")
def get_g8_sign_receipt(g8_no: str) -> dict[str, Any]:
    order = _call(service.g8_view, g8_no)
    receipt = order.get("sign_receipt")
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"G8 {g8_no} 尚未签验，无签验回执")
    return {"ok": True, "item": receipt}
