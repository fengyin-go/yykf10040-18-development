"""钢筋证书清单、炉批报告导入与 G8 分项核证领域服务。

本模块把题述业务规则固化为可重复执行的状态机：

* 原始清单/报告文件按字节哈希幂等，重复上传沿用原导入回执；
* 报告身份由“炉批 + 清单 + 检测项目 + 报告编号 + 版本”共同确定，
  邻炉批同号报告不得并入 R9/C19；
* 导入回执区分“已签发原件”和“只有数量、编号的待补行”；
* G8 只认 R9/C19 的有效原件；当面验签的签发联可作为现场签验依据，
  副联未归档不阻塞，但会单独显示缺件；
* G8 签验回执是不可变快照，原单只签一次；事后副联归档只更新当前取证视图，
  不回溯改变现场签验依据。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class WorkflowError(Exception):
    """业务规则不满足；路由层转换为 HTTP 响应。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def business_time(value: Any) -> str:
    """接受 ISO 时间；空值取当前 UTC 时间，非法值保留原文以便审计。"""
    if value is None or str(value).strip() == "":
        return now_iso()
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat(timespec="seconds")
    except ValueError:
        return text


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class RebarCertificateService:
    """JSON 持久化的钢筋证书工作流；所有写操作在同一把锁内完成。"""

    def __init__(self, state_path: str | Path | None = None) -> None:
        default_path = Path(__file__).resolve().parents[2] / "runtime" / "rebar_certificate.json"
        self.state_path = Path(
            state_path
            or os.getenv("REBAR_CERTIFICATE_STATE")
            or default_path
        )
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.state = self._load_state()

    # ------------------------------------------------------------------
    # 持久化与基础读取
    # ------------------------------------------------------------------
    def _initial_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "created_at": now_iso(),
            "counters": {"receipt": 0, "report": 0, "g8": 0, "sign": 0, "task": 0},
            "file_index": {},
            "lists": {},
            "list_rows": {},
            "receipts": {},
            "reports": {},
            "g8_orders": {},
            "sign_receipts": {},
            "review_tasks": [],
            "events": [],
        }

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return self._initial_state()
        try:
            loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # 损坏的运行期文件不应静默覆盖；交由调用方处理。
            raise WorkflowError(f"钢筋证书工作流状态文件无法读取：{self.state_path}", 500)
        state = self._initial_state()
        state.update(loaded)
        for key, default in self._initial_state().items():
            state.setdefault(key, default)
        return state

    def _save_locked(self) -> None:
        temporary = self.state_path.with_name(f".{self.state_path.name}.tmp")
        temporary.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2, sort_keys=False),
            encoding="utf-8",
        )
        os.replace(temporary, self.state_path)

    def _event(self, kind: str, message: str, **data: Any) -> None:
        self.state["events"].append(
            {"at": now_iso(), "kind": kind, "message": message, "data": data}
        )
        if len(self.state["events"]) > 1000:
            self.state["events"] = self.state["events"][-1000:]

    @staticmethod
    def _view(value: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(value)

    def _receipt_or_404(self, receipt_no: str) -> dict[str, Any]:
        receipt = self.state["receipts"].get(str(receipt_no))
        if receipt is None:
            raise WorkflowError(f"证书导入回执不存在：{receipt_no}", 404)
        return receipt

    def _g8_or_404(self, g8_no: str) -> dict[str, Any]:
        order = self.state["g8_orders"].get(str(g8_no))
        if order is None:
            raise WorkflowError(f"G8 分项核证单不存在：{g8_no}", 404)
        return order

    def _report_or_404(self, report_id: str) -> dict[str, Any]:
        report = self.state["reports"].get(str(report_id))
        if report is None:
            raise WorkflowError(f"炉批报告不存在：{report_id}", 404)
        return report

    # ------------------------------------------------------------------
    # 文件导入与回执
    # ------------------------------------------------------------------
    def _decode_upload(self, payload: dict[str, Any]) -> bytes:
        if payload.get("content_base64"):
            try:
                return base64.b64decode(str(payload["content_base64"]), validate=True)
            except Exception as exc:  # noqa: BLE001 - 对外只暴露统一业务错误
                raise WorkflowError("上传文件的 Base64 内容无法解码") from exc
        if payload.get("content_text") is not None:
            return str(payload["content_text"]).encode("utf-8")
        raise WorkflowError("上传请求缺少 content_base64 或 content_text")

    def _parse_manifest(self, raw: bytes, file_name: str) -> dict[str, Any]:
        text = raw.decode("utf-8-sig")
        if file_name.lower().endswith(".csv") or text.lstrip().startswith("line_no,"):
            import csv
            import io

            reader = csv.DictReader(io.StringIO(text))
            rows: list[dict[str, Any]] = []
            for csv_row in reader:
                row = {key: (value or "").strip() for key, value in csv_row.items() if key}
                has_original = str(row.get("has_original", "")).lower() in {"1", "true", "yes", "是"}
                if has_original and row.get("report_no"):
                    row["report"] = {
                        "report_id": row.get("report_id") or None,
                        "report_no": row["report_no"],
                        "report_code": row.get("report_code") or row["report_no"],
                        "issue_version": row.get("issue_version") or "V1",
                        "item": row.get("item", ""),
                        "furnace_batch": row.get("furnace_batch", ""),
                        "list_code": row.get("list_code", ""),
                        "conclusion": row.get("conclusion", "合格"),
                        "status": "有效",
                    }
                rows.append(row)
            first = rows[0] if rows else {}
            return {
                "list": {
                    "list_code": first.get("list_code", ""),
                    "furnace_batch": first.get("furnace_batch", ""),
                    "title": file_name,
                },
                "rows": rows,
            }
        try:
            manifest = json.loads(text)
        except json.JSONDecodeError as exc:
            raise WorkflowError(f"上传清单不是有效 JSON/CSV：{exc}") from exc
        if not isinstance(manifest, dict):
            raise WorkflowError("上传清单顶层必须是对象")
        return manifest

    @staticmethod
    def _report_identity(data: dict[str, Any]) -> str:
        explicit = data.get("report_id")
        if explicit:
            return str(explicit)
        parts = [
            data.get("furnace_batch", ""),
            data.get("list_code", ""),
            data.get("item", ""),
            data.get("report_code") or data.get("report_no", ""),
            data.get("issue_version", "V1"),
        ]
        slug = "-".join(str(part).replace("/", "-").replace(" ", "") for part in parts)
        return f"RP-{slug}"

    def _normalize_copies(self, report_data: dict[str, Any]) -> dict[str, Any]:
        copies: dict[str, Any] = {}
        for copy in report_data.get("copies", []) or []:
            if not isinstance(copy, dict) or not copy.get("copy_type"):
                continue
            copy_type = str(copy["copy_type"])
            copies[copy_type] = {
                "copy_type": copy_type,
                "copy_no": copy.get("copy_no") or report_data.get("report_no", ""),
                "status": copy.get("status") or (
                    "已签发" if copy_type == "签发联" else "待归档"
                ),
                "issued_at": copy.get("issued_at") or report_data.get("issued_at"),
                "actual_received_at": copy.get("actual_received_at"),
                "archived_at": copy.get("archived_at"),
                "archived_by": copy.get("archived_by"),
                "archive_location": copy.get("archive_location"),
                "counterpart_issue_no": copy.get("counterpart_issue_no"),
                "note": copy.get("note"),
            }
        # 允许用顶层字段表达单一签发联。
        if report_data.get("copy_type") == "签发联" and "签发联" not in copies:
            copies["签发联"] = {
                "copy_type": "签发联",
                "copy_no": report_data.get("original_document_no") or report_data.get("report_no"),
                "status": report_data.get("copy_status", "已签发"),
                "issued_at": report_data.get("issued_at"),
            }
        copies.setdefault(
            "签发联",
            {
                "copy_type": "签发联",
                "copy_no": report_data.get("original_document_no") or report_data.get("report_no"),
                "status": "已签发",
                "issued_at": report_data.get("issued_at"),
            },
        )
        copies.setdefault(
            "副联",
            {
                "copy_type": "副联",
                "copy_no": report_data.get("counterpart_issue_no"),
                "status": "待归档",
                "issue_no": report_data.get("report_no"),
            },
        )
        return copies

    def _upsert_report(
        self,
        report_data: dict[str, Any],
        *,
        receipt_no: str | None = None,
        source_file: str | None = None,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        required = ["report_no", "item", "issue_version", "furnace_batch"]
        missing = [field for field in required if not str(report_data.get(field) or "").strip()]
        if missing:
            raise WorkflowError(f"炉批报告缺少关键字段：{'、'.join(missing)}")
        report_id = self._report_identity(report_data)
        at = business_time(occurred_at)
        existing = self.state["reports"].get(report_id)
        if existing is None:
            report: dict[str, Any] = {
                "id": report_id,
                "report_no": str(report_data["report_no"]),
                "report_code": str(report_data.get("report_code") or report_data["report_no"]),
                "issue_version": str(report_data["issue_version"]),
                "item": str(report_data["item"]),
                "spec": report_data.get("spec", ""),
                "furnace_batch": str(report_data["furnace_batch"]),
                "list_code": str(report_data.get("list_code") or ""),
                "conclusion": report_data.get("conclusion", "合格"),
                "result_summary": report_data.get("result_summary", ""),
                "issuer": report_data.get("issuer", "试验室"),
                "issued_at": business_time(report_data.get("issued_at")) if report_data.get("issued_at") else at,
                "status": report_data.get("status") or "有效",
                "voided_at": None,
                "void_reason": None,
                "void_operator": None,
                "copies": self._normalize_copies(report_data),
                "archive_sync": None,
                "source_receipt_no": receipt_no,
                "source_file": source_file,
                "imported_at": at,
                "updated_at": at,
                "history": [],
            }
            self.state["reports"][report_id] = report
        else:
            report = existing
            for field in [
                "report_no",
                "report_code",
                "issue_version",
                "item",
                "spec",
                "furnace_batch",
                "list_code",
                "conclusion",
                "result_summary",
                "issuer",
            ]:
                if report_data.get(field) is not None:
                    report[field] = report_data[field]
            if report_data.get("issued_at"):
                report["issued_at"] = business_time(report_data["issued_at"])
            incoming_copies = self._normalize_copies(report_data)
            for copy_type, copy in incoming_copies.items():
                current = report.setdefault("copies", {}).setdefault(copy_type, {})
                current.update({k: v for k, v in copy.items() if v is not None})
            report["updated_at"] = at
            if receipt_no:
                report["source_receipt_no"] = receipt_no
            if source_file:
                report["source_file"] = source_file
        report.setdefault("history", []).append(
            {
                "at": at,
                "action": "导入/登记",
                "receipt_no": receipt_no,
                "source_file": source_file,
                "message": report_data.get("history_message", "炉批报告进入证书工作流"),
            }
        )
        return report

    def import_file(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            raw = self._decode_upload(payload)
            digest = sha256_bytes(raw)
            existing_receipt_no = self.state["file_index"].get(digest)
            if existing_receipt_no:
                receipt = self._receipt_or_404(existing_receipt_no)
                receipt["duplicate_upload_count"] = int(
                    receipt.get("duplicate_upload_count", 0)
                ) + 1
                self._event(
                    "certificate.duplicate_upload",
                    "原文件重复上传，沿用原导入行回执",
                    receipt_no=receipt["receipt_no"],
                    source_sha256=digest,
                    file_name=receipt.get("source_file_name"),
                )
                self._save_locked()
                return self.receipt_view(
                    receipt["receipt_no"], duplicate=True, reused=True
                )

            file_name = str(payload.get("file_name") or "certificate-upload.json")
            manifest = self._parse_manifest(raw, file_name)
            list_data = _as_dict(manifest.get("list"))
            list_code = str(
                payload.get("list_code")
                or list_data.get("list_code")
                or manifest.get("list_code")
                or ""
            ).strip()
            furnace_batch = str(
                payload.get("furnace_batch")
                or list_data.get("furnace_batch")
                or manifest.get("furnace_batch")
                or ""
            ).strip()
            if not list_code or not furnace_batch:
                raise WorkflowError("清单必须包含 list_code（清单编号）和 furnace_batch（炉批编号）")

            receipt_no = str(
                payload.get("receipt_no")
                or manifest.get("receipt_no")
                or f"CIR-{datetime.now().strftime('%Y%m%d')}-{self.state['counters']['receipt'] + 1:03d}"
            )
            if receipt_no in self.state["receipts"]:
                raise WorkflowError(f"导入回执编号已存在：{receipt_no}", 409)

            uploaded_at = business_time(payload.get("occurred_at") or manifest.get("uploaded_at"))
            receipt = {
                "receipt_no": receipt_no,
                "list_code": list_code,
                "furnace_batch": furnace_batch,
                "title": list_data.get("title") or manifest.get("title") or f"{furnace_batch} {list_code} 钢筋证书清单",
                "source_file_name": file_name,
                "source_sha256": digest,
                "operator": payload.get("operator") or manifest.get("operator") or "检测员",
                "uploaded_at": uploaded_at,
                "status": "已回执",
                "message": "证书清单已上传，炉批报告已导入；可按本回执领用 C19 对应报告",
                "issued_report_ids": [],
                "pending_list_rows": [],
                "import_lines": [],
                "duplicate_upload_count": 0,
            }

            self.state["lists"][list_code] = {
                "list_code": list_code,
                "furnace_batch": furnace_batch,
                "title": receipt["title"],
                "source_receipt_no": receipt_no,
                "updated_at": uploaded_at,
                "rows": [],
            }

            rows = manifest.get("rows")
            if not isinstance(rows, list):
                raise WorkflowError("清单 rows 必须是数组")
            for raw_row in rows:
                row = _as_dict(raw_row)
                line_no = row.get("line_no") or len(receipt["import_lines"]) + 1
                item = str(row.get("item") or "").strip()
                certificate_no = str(row.get("certificate_no") or row.get("编号") or "").strip()
                quantity = row.get("quantity") or row.get("数量") or ""
                if not item:
                    raise WorkflowError(f"第 {line_no} 行缺少检测项目（拉伸/弯曲）")
                list_line = {
                    "line_no": line_no,
                    "list_code": list_code,
                    "furnace_batch": furnace_batch,
                    "item": item,
                    "spec": row.get("spec", ""),
                    "quantity": quantity,
                    "certificate_no": certificate_no,
                    "status": "仅清单待补",
                    "source_file_name": file_name,
                }
                report_data = _as_dict(row.get("report"))
                has_issued_original = bool(
                    report_data.get("report_no")
                    and report_data.get("issue_version")
                    and (report_data.get("has_original", True) is not False)
                )
                if has_issued_original:
                    report_data.setdefault("list_code", list_code)
                    report_data.setdefault("furnace_batch", furnace_batch)
                    report = self._upsert_report(
                        report_data,
                        receipt_no=receipt_no,
                        source_file=file_name,
                        occurred_at=uploaded_at,
                    )
                    list_line["report_id"] = report["id"]
                    list_line["report_no"] = report["report_no"]
                    list_line["issue_version"] = report["issue_version"]
                    list_line["status"] = "已签发原件"
                    receipt["issued_report_ids"].append(report["id"])
                    receipt["import_lines"].append(
                        {
                            "line_no": line_no,
                            "kind": "issued_original",
                            "item": item,
                            "report_id": report["id"],
                            "report_no": report["report_no"],
                            "issue_version": report["issue_version"],
                            "furnace_batch": report["furnace_batch"],
                            "status": report["status"],
                        }
                    )
                else:
                    receipt["pending_list_rows"].append(list_line)
                    receipt["import_lines"].append(
                        {
                            "line_no": line_no,
                            "kind": "list_only_pending",
                            "item": item,
                            "certificate_no": certificate_no,
                            "quantity": quantity,
                            "status": "待补签发原件",
                        }
                    )
                self.state["list_rows"][f"{list_code}:{line_no}"] = list_line
                self.state["lists"][list_code]["rows"].append(copy.deepcopy(list_line))

            receipt["summary"] = {
                "total_rows": len(rows),
                "issued_original_count": len(receipt["issued_report_ids"]),
                "pending_list_row_count": len(receipt["pending_list_rows"]),
                "split": "已签发原件 / 仅有数量与编号的待补行",
            }
            self.state["receipts"][receipt_no] = receipt
            self.state["file_index"][digest] = receipt_no
            self.state["counters"]["receipt"] += 1
            self._event(
                "certificate.imported",
                "证书清单与炉批报告导入并发放回执",
                receipt_no=receipt_no,
                list_code=list_code,
                furnace_batch=furnace_batch,
                issued=len(receipt["issued_report_ids"]),
                pending=len(receipt["pending_list_rows"]),
            )
            self._save_locked()
            return self.receipt_view(receipt_no)

    def receipt_view(
        self, receipt_no: str, *, duplicate: bool = False, reused: bool = False
    ) -> dict[str, Any]:
        with self._lock:
            receipt = self._receipt_or_404(receipt_no)
            view = copy.deepcopy(receipt)
            view["issued_originals"] = [
                self.report_view(report_id) for report_id in receipt["issued_report_ids"]
            ]
            view["usable_reports"] = [
                report
                for report in view["issued_originals"]
                if report["furnace_batch"] == receipt["furnace_batch"]
                and report["list_code"] == receipt["list_code"]
                and report["status"] == "有效"
            ]
            view["duplicate"] = duplicate
            view["reused_receipt_no"] = receipt_no if reused else None
            view["message"] = (
                "原文件重复上传，沿用原导入行回执"
                if duplicate
                else receipt.get("message", "导入回执已生成")
            )
            return view

    def list_receipts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.receipt_view(no) for no in sorted(self.state["receipts"])]

    def report_view(self, report_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._report_or_404(report_id))

    def list_reports(
        self,
        *,
        furnace_batch: str | None = None,
        list_code: str | None = None,
        item: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = [copy.deepcopy(report) for report in self.state["reports"].values()]
        if furnace_batch:
            rows = [r for r in rows if r.get("furnace_batch") == furnace_batch]
        if list_code:
            rows = [r for r in rows if r.get("list_code") == list_code]
        if item:
            rows = [r for r in rows if r.get("item") == item]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return sorted(rows, key=lambda r: r["id"])

    # ------------------------------------------------------------------
    # 报告作废与副联归档
    # ------------------------------------------------------------------
    def void_report(self, report_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            report = self._report_or_404(report_id)
            if report["status"] == "已作废":
                raise WorkflowError(f"报告 {report_id} 已作废，不能重复作废", 409)
            at = business_time(payload.get("occurred_at"))
            reason = str(payload.get("reason") or "检测报告作废，不得继续作为验收依据").strip()
            operator = payload.get("operator") or "检测报告复核员"
            report["status"] = "已作废"
            report["voided_at"] = at
            report["void_reason"] = reason
            report["void_operator"] = operator
            report["updated_at"] = at
            report["history"].append(
                {"at": at, "action": "作废", "operator": operator, "message": reason}
            )

            affected_g8: list[str] = []
            for order in self.state["g8_orders"].values():
                touched = False
                for item in order.get("items", []):
                    evidence = item.get("evidence") or {}
                    if evidence.get("report_id") == report_id:
                        item["evidence_state"] = "invalid_voided"
                        item["invalid_reason"] = f"{report['item']} {report['issue_version']} 已作废：{reason}"
                        touched = True
                if touched and order.get("status") != "已签验":
                    order["status"] = "缺项待复核"
                    order["updated_at"] = at
                    affected_g8.append(order["g8_no"])

            self._event(
                "report.voided",
                f"{report['furnace_batch']}/{report['list_code']} {report['item']} {report['issue_version']} 已作废",
                report_id=report_id,
                reason=reason,
                affected_g8=affected_g8,
            )
            self._save_locked()
            return {
                "ok": True,
                "message": f"{report['item']} {report['issue_version']} 已作废，原报告保留历史",
                "report": self.report_view(report_id),
                "affected_g8": affected_g8,
            }

    def archive_counterpart(self, report_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            report = self._report_or_404(report_id)
            if report["status"] == "已作废":
                raise WorkflowError("已作废报告不能归档为有效副联", 409)
            copies = report.setdefault("copies", {})
            counterpart = copies.setdefault("副联", {})
            if counterpart.get("status") == "已归档":
                return {
                    "ok": True,
                    "duplicate": True,
                    "message": "相符副联已按原签发编号归档，沿用原归档记录",
                    "report": self.report_view(report_id),
                    "evidence_sync": report.get("archive_sync"),
                }

            received_at = business_time(
                payload.get("actual_received_at") or payload.get("received_at")
            )
            archived_at = now_iso()
            counterpart_issue_no = str(
                payload.get("counterpart_issue_no")
                or payload.get("copy_no")
                or counterpart.get("counterpart_issue_no")
                or f"FL-{report['report_no']}"
            )
            original_issue_no = str(
                payload.get("issue_no")
                or counterpart.get("issue_no")
                or f"{report['report_no']}/{report['issue_version']}"
            )
            counterpart.update(
                {
                    "copy_type": "副联",
                    "copy_no": counterpart_issue_no,
                    "counterpart_issue_no": counterpart_issue_no,
                    "issue_no": original_issue_no,
                    "status": "已归档",
                    "actual_received_at": received_at,
                    "archived_at": archived_at,
                    "archived_by": payload.get("archived_by") or "检测报告归档员",
                    "archive_location": payload.get("archive_location") or "检测报告档案室",
                    "note": payload.get("note") or "晚到副联按原签发编号归档",
                }
            )
            sync = {
                "report_id": report_id,
                "original_issue_no": original_issue_no,
                "report_no": report["report_no"],
                "issue_version": report["issue_version"],
                "counterpart_issue_no": counterpart_issue_no,
                "actual_received_at": received_at,
                "archived_at": archived_at,
                "synced_at": archived_at,
            }
            report["archive_sync"] = sync
            report["updated_at"] = archived_at
            report["history"].append(
                {
                    "at": archived_at,
                    "action": "副联归档",
                    "counterpart_issue_no": counterpart_issue_no,
                    "actual_received_at": received_at,
                    "message": "检测报告归档数据同步副联签发编号和实际收件时间",
                }
            )

            affected_g8: list[str] = []
            for order in self.state["g8_orders"].values():
                linked = any(
                    (item.get("evidence") or {}).get("report_id") == report_id
                    for item in order.get("items", [])
                )
                if linked:
                    affected_g8.append(order["g8_no"])
                for task in self.state["review_tasks"]:
                    if (
                        task.get("g8_no") == order["g8_no"]
                        and task.get("replacement_report_id") == report_id
                        and task.get("status") in {"待复核", "已补现场签发联", "已补核证原件"}
                    ):
                        task["status"] = "已闭环"
                        task["closed_at"] = archived_at
                        task["closure"] = "相符副联已按原签发编号归档"

            self._event(
                "report.counterpart_archived",
                "副联归档并同步签发编号与实际收件时间",
                **sync,
                affected_g8=affected_g8,
            )
            self._save_locked()
            return {
                "ok": True,
                "message": f"副联 {counterpart_issue_no} 已按原签发编号 {report['report_no']} 归档",
                "report": self.report_view(report_id),
                "evidence_sync": sync,
                "affected_g8": affected_g8,
            }

    # ------------------------------------------------------------------
    # G8 核证单与取证视图
    # ------------------------------------------------------------------
    def create_g8(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            g8_no = str(payload.get("g8_no") or "").strip()
            if not g8_no:
                raise WorkflowError("必须提供 G8 核证单编号，例如 G8")
            if g8_no in self.state["g8_orders"]:
                raise WorkflowError(f"G8 核证单已存在：{g8_no}", 409)
            receipt_no = str(payload.get("receipt_no") or "").strip()
            receipt = self._receipt_or_404(receipt_no)
            batch_no = str(payload.get("batch_no") or receipt["furnace_batch"]).strip()
            list_code = str(payload.get("list_code") or receipt["list_code"]).strip()
            if batch_no != receipt["furnace_batch"] or list_code != receipt["list_code"]:
                raise WorkflowError(
                    f"G8 只能领用回执 {receipt_no} 的 {receipt['furnace_batch']}/{receipt['list_code']}"
                )
            requested_items = payload.get("items")
            if isinstance(requested_items, list) and requested_items:
                item_names = [str(item.get("item") or item).strip() for item in requested_items]
            else:
                item_names = ["拉伸", "弯曲"]
            at = business_time(payload.get("submitted_at"))
            order = {
                "g8_no": g8_no,
                "title": payload.get("title") or f"{batch_no}/{list_code} 钢筋分项核证单",
                "batch_no": batch_no,
                "list_code": list_code,
                "receipt_no": receipt_no,
                "acceptance_part": payload.get("acceptance_part") or "R9 炉批钢筋验收部位",
                "operator": payload.get("operator") or "钢筋验收员",
                "status": "核证中",
                "created_at": at,
                "updated_at": at,
                "items": [
                    {
                        "item": name,
                        "required": True,
                        "status": "待核证",
                        "evidence": None,
                        "history": [],
                    }
                    for name in item_names
                ],
                "last_returned_at": None,
                "sign_receipt_no": None,
                "signed_at": None,
                "supervisor": None,
                "batch_disposition": None,
            }
            self.state["g8_orders"][g8_no] = order
            self.state["counters"]["g8"] += 1
            self._event(
                "g8.created",
                "钢筋验收按证书导入回执领用 C19 报告并提交 G8 分项核证",
                g8_no=g8_no,
                receipt_no=receipt_no,
                items=item_names,
            )
            self._save_locked()
            return self.g8_view(g8_no)

    def _counterpart_view(self, report: dict[str, Any] | None) -> dict[str, Any]:
        if not report:
            return {"status": "无报告"}
        counterpart = report.get("copies", {}).get("副联", {})
        return {
            "copy_type": "副联",
            "status": counterpart.get("status", "待归档"),
            "issue_no": counterpart.get("issue_no")
            or f"{report.get('report_no')}/{report.get('issue_version')}",
            "counterpart_issue_no": counterpart.get("counterpart_issue_no") or counterpart.get("copy_no"),
            "actual_received_at": counterpart.get("actual_received_at"),
            "archived_at": counterpart.get("archived_at"),
            "archived_by": counterpart.get("archived_by"),
        }

    def _evidence_view(
        self, evidence: dict[str, Any] | None, report: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if not evidence:
            return None
        result = copy.deepcopy(evidence)
        result["report"] = self._view(report) if report else None
        result["counterpart"] = self._counterpart_view(report)
        return result

    def _assessment_locked(self, order: dict[str, Any]) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        face_blockers: list[str] = []
        archive_blockers: list[str] = []
        actual_missing: list[dict[str, Any]] = []

        for item in order["items"]:
            evidence = item.get("evidence")
            report = (
                self.state["reports"].get(evidence.get("report_id")) if evidence else None
            )
            current_evidence = self._evidence_view(evidence, report)
            state = "missing"
            reasons: list[str] = []

            if not evidence:
                reasons.append("尚未登记可用证据")
            elif report is None:
                reasons.append("证据引用的报告不存在")
            elif report.get("status") != "有效":
                state = "invalid"
                reasons.append(
                    f"{report.get('item')} {report.get('issue_version')} 已作废："
                    f"{report.get('void_reason') or '检测报告作废'}"
                )
                actual_missing.append(
                    {
                        "type": "voided_report",
                        "item": item["item"],
                        "report_id": report["id"],
                        "report_no": report["report_no"],
                        "issue_version": report["issue_version"],
                        "detail": report.get("void_reason"),
                    }
                )
            elif evidence.get("verification_result") not in {
                "原件核证合格",
                "当面验签相符",
            }:
                reasons.append("证据尚未完成核证/验签")
            else:
                state = "ready"

            if state != "ready":
                face_blockers.append(f"{item['item']}：{'；'.join(reasons)}")

            counterpart = self._counterpart_view(report)
            if report and report.get("status") == "有效" and evidence:
                if counterpart.get("status") != "已归档":
                    gap = {
                        "type": "counterpart_pending",
                        "item": item["item"],
                        "report_id": report["id"],
                        "report_no": report["report_no"],
                        "issue_version": report["issue_version"],
                        "counterpart_issue_no": counterpart.get("counterpart_issue_no"),
                        "detail": "检测报告归档员尚未收到/归档相符副联",
                    }
                    actual_missing.append(gap)
                    # 只有现场签发联作为签验依据时，副联缺失不阻断现场签验；
                    # 选择“等副联对齐后签验”的通道时才阻断。
                    if evidence.get("channel") == "FACE_SIGNED_COPY":
                        archive_blockers.append(
                            f"{item['item']} {report['issue_version']} 副联尚未归档"
                        )
                    else:
                        # 对普通原件核证，若业务要求两端对齐，则同样需要副联归档。
                        archive_blockers.append(
                            f"{item['item']} {report['issue_version']} 副联尚未归档"
                        )

            items.append(
                {
                    "item": item["item"],
                    "required": item.get("required", True),
                    "state": state,
                    "reasons": reasons,
                    "current_evidence": current_evidence,
                    "g8_original_verification": (
                        {
                            "channel": evidence.get("channel"),
                            "evidence_kind": evidence.get("evidence_kind"),
                            "original_document_no": evidence.get("original_document_no"),
                            "verifier": evidence.get("verifier"),
                            "verified_at": evidence.get("verified_at"),
                            "registered_at": evidence.get("registered_at"),
                            "result": evidence.get("verification_result"),
                        }
                        if evidence
                        else None
                    ),
                    "counterpart_receipt": counterpart,
                }
            )

        face_allowed = not face_blockers
        archive_allowed = not archive_blockers and not face_blockers
        return {
            "g8_no": order["g8_no"],
            "batch_no": order["batch_no"],
            "list_code": order["list_code"],
            "receipt_no": order["receipt_no"],
            "status": order["status"],
            "items": items,
            "actual_missing_documents": actual_missing,
            "missing_count": len(actual_missing),
            "sign_eligibility": {
                "FACE_SIGNED_COPY": {
                    "allowed": face_allowed,
                    "blockers": face_blockers,
                    "rule": "R9 有效原件经 G8 当面验签后即可现场签验；副联可仍待归档",
                },
                "COUNTERPART_ARCHIVED": {
                    "allowed": archive_allowed,
                    "blockers": archive_blockers,
                    "rule": "签验时同时对齐 G8 原验签时间与副联实际收件/归档信息",
                },
            },
            "batch_usable": face_allowed,
            "open_review_tasks": [
                task
                for task in self.state["review_tasks"]
                if task.get("g8_no") == order["g8_no"]
                and task.get("status") in {"待复核", "已补现场签发联", "已补核证原件"}
            ],
        }

    def g8_view(self, g8_no: str) -> dict[str, Any]:
        with self._lock:
            order = self._g8_or_404(g8_no)
            view = copy.deepcopy(order)
            view["assessment"] = self._assessment_locked(order)
            sign_no = order.get("sign_receipt_no")
            view["sign_receipt"] = (
                copy.deepcopy(self.state["sign_receipts"].get(sign_no))
                if sign_no
                else None
            )
            return view

    def register_evidence(self, g8_no: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            order = self._g8_or_404(g8_no)
            if order.get("sign_receipt_no"):
                raise WorkflowError(
                    f"G8 {g8_no} 已签验，证据已按当时依据快照固定，不能再变更", 409
                )
            item_name = str(payload.get("item") or "").strip()
            item = next((x for x in order["items"] if x["item"] == item_name), None)
            if item is None:
                raise WorkflowError(f"G8 {g8_no} 没有分项：{item_name}", 404)

            report_data = _as_dict(payload.get("report"))
            report_id = str(payload.get("report_id") or report_data.get("report_id") or "")
            linked_receipt_no = order.get("receipt_no")
            report: dict[str, Any] | None = None
            if report_id and report_id in self.state["reports"]:
                report = self.state["reports"][report_id]
                if report_data:
                    report = self._upsert_report(
                        {**report_data, "report_id": report_id},
                        receipt_no=linked_receipt_no,
                        source_file=payload.get("source_file"),
                        occurred_at=payload.get("verified_at"),
                    )
            elif report_data:
                report = self._upsert_report(
                    report_data,
                    receipt_no=linked_receipt_no,
                    source_file=payload.get("source_file") or "G8 当面验签签发联",
                    occurred_at=payload.get("verified_at"),
                )
            elif report_id:
                report = self._report_or_404(report_id)
            else:
                raise WorkflowError("登记证据必须提供 report_id 或 report 内容")

            if report["furnace_batch"] != order["batch_no"] or report["list_code"] != order["list_code"]:
                raise WorkflowError(
                    f"G8 {g8_no} 的{order['batch_no']}/{order['list_code']}分项只认 R9/C19 有效原件；"
                    f"提交的是 {report['furnace_batch']}/{report['list_code']} {report['id']}，邻炉批同号报告不得混用",
                    422,
                )
            if report["item"] != item_name:
                raise WorkflowError(
                    f"G8 分项为「{item_name}」，报告项目为「{report['item']}」", 422
                )
            if report["status"] != "有效":
                raise WorkflowError(
                    f"{report['item']} {report['issue_version']} 已作废，不能作为 G8 可用证据",
                    422,
                )

            # 现场补来的换发 V2 签发联仍挂在原 C19 导入回执下，
            # 使回执的“实际可交验报告”视图能看到当前有效替代件。
            linked_receipt = self.state["receipts"].get(linked_receipt_no)
            if linked_receipt is not None and report["id"] not in linked_receipt["issued_report_ids"]:
                linked_receipt["issued_report_ids"].append(report["id"])
                linked_receipt["import_lines"].append(
                    {
                        "line_no": f"G8-{g8_no}-{item_name}",
                        "kind": "issued_original_replacement",
                        "item": item_name,
                        "report_id": report["id"],
                        "report_no": report["report_no"],
                        "issue_version": report["issue_version"],
                        "furnace_batch": report["furnace_batch"],
                        "status": report["status"],
                        "source": "G8 当面验签登记",
                    }
                )
                linked_receipt["summary"]["issued_original_count"] = len(
                    linked_receipt["issued_report_ids"]
                )
                linked_receipt["summary"]["replacement_count"] = int(
                    linked_receipt["summary"].get("replacement_count", 0)
                ) + 1

            channel = str(payload.get("channel") or "ORIGINAL_VERIFIED")
            verified_at = business_time(payload.get("verified_at"))
            verifier = str(payload.get("verifier") or "核证员")
            original_document_no = str(
                payload.get("original_document_no")
                or report.get("original_document_no")
                or report["report_no"]
            )
            registered_at = now_iso()

            if channel == "FACE_SIGNED_COPY":
                if payload.get("face_verified") is not True and payload.get("signature_checked") is not True:
                    raise WorkflowError("当面验签登记必须确认签名/印章已当面核验相符", 422)
                signed_copy = report.setdefault("copies", {}).setdefault("签发联", {})
                if signed_copy.get("status") == "已作废":
                    raise WorkflowError("该签发联已作废，不能验签使用", 422)
                signed_copy.update(
                    {
                        "copy_type": "签发联",
                        "copy_no": original_document_no,
                        "status": "现场验签留存",
                        "g8_no": g8_no,
                        "face_verifier": verifier,
                        "face_verified_at": verified_at,
                    }
                )
                evidence = {
                    "evidence_id": f"GE-{g8_no}-{item_name}-{report['issue_version']}",
                    "item": item_name,
                    "channel": "FACE_SIGNED_COPY",
                    "evidence_kind": "已当面验签的已签发原件（签发联）",
                    "report_id": report["id"],
                    "report_no": report["report_no"],
                    "report_code": report.get("report_code"),
                    "issue_version": report["issue_version"],
                    "furnace_batch": report["furnace_batch"],
                    "list_code": report["list_code"],
                    "original_document_no": original_document_no,
                    "copy_type": "签发联",
                    "verifier": verifier,
                    "verified_at": verified_at,
                    "face_verified_at": verified_at,
                    "registered_at": registered_at,
                    "verification_result": "当面验签相符",
                    "face_checks": payload.get("face_checks")
                    or {"signature": "相符", "seal": "相符", "document_no": original_document_no},
                    "note": payload.get("note") or "送检员现场送来已签发 V2 签发联，核证员当面验签",
                }
            else:
                evidence = {
                    "evidence_id": f"GE-{g8_no}-{item_name}-{report['issue_version']}",
                    "item": item_name,
                    "channel": "ORIGINAL_VERIFIED",
                    "evidence_kind": "原件已核证",
                    "report_id": report["id"],
                    "report_no": report["report_no"],
                    "report_code": report.get("report_code"),
                    "issue_version": report["issue_version"],
                    "furnace_batch": report["furnace_batch"],
                    "list_code": report["list_code"],
                    "original_document_no": original_document_no,
                    "copy_type": payload.get("copy_type") or "签发联",
                    "verifier": verifier,
                    "verified_at": verified_at,
                    "registered_at": registered_at,
                    "verification_result": "原件核证合格",
                    "note": payload.get("note") or "拉伸试验 V1 原件已核证",
                }
                report["verification"] = {
                    "g8_no": g8_no,
                    "verifier": verifier,
                    "verified_at": verified_at,
                    "original_document_no": original_document_no,
                }

            if item.get("evidence"):
                item.setdefault("history", []).append(
                    {"at": registered_at, "action": "evidence_replaced", "previous": item["evidence"]}
                )
            item["evidence"] = evidence
            item["status"] = "已核证"
            item.pop("evidence_state", None)
            item.pop("invalid_reason", None)
            item["updated_at"] = registered_at
            order["updated_at"] = registered_at
            if order["status"] == "缺项待复核":
                order["status"] = "核证中"

            for task in self.state["review_tasks"]:
                if task.get("g8_no") == g8_no and task.get("item") == item_name and task.get("status") == "待复核":
                    task["status"] = "已补现场签发联" if channel == "FACE_SIGNED_COPY" else "已补核证原件"
                    task["resolved_at"] = registered_at
                    task["resolution"] = evidence["evidence_kind"]
                    if channel == "FACE_SIGNED_COPY":
                        task["replacement_report_id"] = report["id"]

            self._event(
                "g8.evidence_registered",
                f"G8 {g8_no} 登记 {item_name} 证据：{report['issue_version']} {evidence['evidence_kind']}",
                g8_no=g8_no,
                item=item_name,
                report_id=report["id"],
                channel=channel,
                original_document_no=original_document_no,
                verified_at=verified_at,
            )
            self._save_locked()
            return {
                "ok": True,
                "message": f"G8 {g8_no} 的{item_name}证据已登记并完成核证",
                "evidence": self._view(evidence),
                "g8": self.g8_view(g8_no),
                "report": self.report_view(report["id"]),
            }

    def return_missing(self, g8_no: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            order = self._g8_or_404(g8_no)
            assessment = self._assessment_locked(order)
            unavailable = [item for item in assessment["items"] if item["state"] != "ready"]
            if not unavailable:
                raise WorkflowError("G8 各分项均有可用证据，无需退回检测报告复核", 409)
            operator = payload.get("operator") or "钢筋验收员"
            at = business_time(payload.get("occurred_at"))
            tasks: list[dict[str, Any]] = []
            for item in unavailable:
                item_name = item["item"]
                missing_report_ids = [
                    str(x.get("report_id"))
                    for x in assessment["actual_missing_documents"]
                    if x.get("item") == item_name and x.get("report_id")
                ]
                existing = next(
                    (
                        task
                        for task in self.state["review_tasks"]
                        if task.get("g8_no") == g8_no
                        and task.get("item") == item_name
                        and task.get("status") == "待复核"
                    ),
                    None,
                )
                reason = payload.get("reason") or "；".join(item["reasons"]) or "缺少可用试验证据"
                if existing:
                    existing.update(
                        {
                            "reason": reason,
                            "missing_report_ids": sorted(set(missing_report_ids)),
                            "returned_at": at,
                            "returned_by": operator,
                        }
                    )
                    task = existing
                else:
                    self.state["counters"]["task"] += 1
                    task = {
                        "task_no": f"RT-{g8_no}-{item_name}-{self.state['counters']['task']:03d}",
                        "g8_no": g8_no,
                        "batch_no": order["batch_no"],
                        "list_code": order["list_code"],
                        "item": item_name,
                        "status": "待复核",
                        "reason": reason,
                        "missing_report_ids": sorted(set(missing_report_ids)),
                        "returned_by": operator,
                        "returned_at": at,
                        "created_at": at,
                        "resolved_at": None,
                        "replacement_report_id": None,
                    }
                    self.state["review_tasks"].append(task)
                tasks.append(copy.deepcopy(task))

            order["status"] = "缺项待复核"
            order["last_returned_at"] = at
            order["updated_at"] = at
            self._event(
                "g8.missing_returned",
                "弯曲等缺项送回检测报告待复核",
                g8_no=g8_no,
                tasks=[task["task_no"] for task in tasks],
            )
            self._save_locked()
            return {
                "ok": True,
                "message": "缺项已送回检测报告待复核，未使用邻炉批同号报告替代",
                "tasks": tasks,
                "g8": self.g8_view(g8_no),
            }

    def list_review_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.state["review_tasks"])

    def _sign_evidence_snapshot(
        self, item: dict[str, Any], evidence: dict[str, Any], report: dict[str, Any], signed_at: str
    ) -> dict[str, Any]:
        counterpart = self._counterpart_view(report)
        return {
            "item": item["item"],
            "required": item.get("required", True),
            "evidence_id": evidence.get("evidence_id"),
            "channel": evidence.get("channel"),
            "evidence_kind": evidence.get("evidence_kind"),
            "report_id": report["id"],
            "report_no": report["report_no"],
            "report_code": report.get("report_code"),
            "issue_version": report["issue_version"],
            "furnace_batch": report["furnace_batch"],
            "list_code": report["list_code"],
            "original_document_no": evidence.get("original_document_no"),
            "copy_type": evidence.get("copy_type"),
            "g8_original_verification": {
                "verifier": evidence.get("verifier"),
                "verified_at": evidence.get("verified_at"),
                "registered_at": evidence.get("registered_at"),
                "result": evidence.get("verification_result"),
            },
            "counterpart_at_sign": counterpart,
            "conclusion": report.get("conclusion"),
            "report_status_at_sign": report.get("status"),
            "signed_at": signed_at,
        }

    def sign_g8(self, g8_no: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            order = self._g8_or_404(g8_no)
            if order.get("sign_receipt_no"):
                raise WorkflowError(
                    f"G8 {g8_no} 已由签验回执 {order['sign_receipt_no']} 办理一次签验；原单只办一次",
                    409,
                )
            assessment = self._assessment_locked(order)
            basis = str(payload.get("basis") or "FACE_SIGNED_COPY")
            eligibility = assessment["sign_eligibility"].get(basis)
            if eligibility is None:
                raise WorkflowError(f"未知签验依据通道：{basis}", 422)
            if not eligibility["allowed"]:
                raise WorkflowError(
                    f"当前选择的签验依据不满足：{'；'.join(eligibility['blockers'])}",
                    409,
                )

            signed_at = business_time(payload.get("signed_at"))
            self.state["counters"]["sign"] += 1
            sign_no = str(
                payload.get("sign_receipt_no")
                or f"G8-SIGN-{datetime.now().strftime('%Y%m%d')}-{self.state['counters']['sign']:03d}"
            )
            if sign_no in self.state["sign_receipts"]:
                raise WorkflowError(f"签验回执编号已存在：{sign_no}", 409)
            supervisor = str(payload.get("supervisor") or "监理工程师")
            evidences: list[dict[str, Any]] = []
            void_history: list[dict[str, Any]] = []
            seen_void_reports: set[str] = set()

            def remember_void(report: dict[str, Any]) -> None:
                if report.get("status") != "已作废" or report["id"] in seen_void_reports:
                    return
                seen_void_reports.add(report["id"])
                void_history.append(
                    {
                        "report_id": report["id"],
                        "report_no": report["report_no"],
                        "issue_version": report["issue_version"],
                        "furnace_batch": report["furnace_batch"],
                        "list_code": report["list_code"],
                        "voided_at": report.get("voided_at"),
                        "void_reason": report.get("void_reason"),
                        "retained_as": "历史报告，不参与本次签验",
                    }
                )

            for item in order["items"]:
                evidence = item.get("evidence")
                if not evidence:
                    raise WorkflowError(f"{item['item']} 缺少证据，不能签验")
                report = self._report_or_404(evidence["report_id"])
                evidences.append(self._sign_evidence_snapshot(item, evidence, report, signed_at))
                remember_void(report)
                # 被替换的作废 V1 等前序证据仍在 G8 分项历史中，签验回执要留痕。
                for history_entry in item.get("history", []):
                    previous = history_entry.get("previous") or {}
                    previous_report = self.state["reports"].get(previous.get("report_id"))
                    if previous_report:
                        remember_void(previous_report)

            basis_label = (
                "当面验签签发联（副联归档可后补）"
                if basis == "FACE_SIGNED_COPY"
                else "副联已归档且两端证据对齐"
            )
            receipt = {
                "sign_receipt_no": sign_no,
                "g8_no": g8_no,
                "batch_no": order["batch_no"],
                "list_code": order["list_code"],
                "certificate_receipt_no": order["receipt_no"],
                "supervisor": supervisor,
                "signed_at": signed_at,
                "basis": basis,
                "basis_label": basis_label,
                "decision": "分项核证齐备，同意本次钢筋验收签验，本批钢筋可按计划交用",
                "batch_usable": True,
                "batch_disposition": "允许交用",
                "evidence_count": len(evidences),
                "evidences": evidences,
                "counterpart_state_at_sign": {
                    item["item"]: item["counterpart_at_sign"]["status"] for item in evidences
                },
                "voided_history_retained": void_history,
                "note": payload.get("note")
                or "监理仍从 G8 提交一次签验，未另选取证渠道；签验以当时证据依据为准",
                "created_at": now_iso(),
            }
            self.state["sign_receipts"][sign_no] = receipt
            order["sign_receipt_no"] = sign_no
            order["status"] = "已签验"
            order["signed_at"] = signed_at
            order["supervisor"] = supervisor
            order["batch_disposition"] = "允许交用"
            order["updated_at"] = now_iso()
            self._event(
                "g8.signed",
                f"监理从 G8 提交签验，回执 {sign_no} 列明 {len(evidences)} 项证据",
                g8_no=g8_no,
                sign_receipt_no=sign_no,
                basis=basis,
                batch_usable=True,
            )
            self._save_locked()
            return {
                "ok": True,
                "message": f"监理签验完成：{g8_no} 本批 {order['batch_no']} 可按计划交用",
                "entry": self._view(receipt),
                "sign_receipt": self._view(receipt),
                "g8": self.g8_view(g8_no),
            }

    def get_sign_receipt(self, sign_receipt_no: str) -> dict[str, Any]:
        receipt = self.state["sign_receipts"].get(str(sign_receipt_no))
        if receipt is None:
            raise WorkflowError(f"签验回执不存在：{sign_receipt_no}", 404)
        return self._view(receipt)

    def workflow_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "state_path": str(self.state_path),
                "receipts": self.list_receipts(),
                "reports": self.list_reports(),
                "g8_orders": [self.g8_view(no) for no in sorted(self.state["g8_orders"])],
                "sign_receipts": [
                    self._view(r) for r in self.state["sign_receipts"].values()
                ],
                "review_tasks": self.list_review_tasks(),
                "events": list(self.state["events"][-80:]),
            }


service = RebarCertificateService()
