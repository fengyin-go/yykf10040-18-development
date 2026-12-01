"""R9/C19 钢筋证书工作流的回归测试（标准库 unittest，无需 pytest）。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.services.rebar_certificate import RebarCertificateService, WorkflowError


def r9_manifest() -> dict:
    return {
        "list": {"list_code": "C19", "furnace_batch": "R9", "title": "R9 C19"},
        "rows": [
            {
                "line_no": 1,
                "item": "拉伸",
                "spec": "HRB400E Φ20",
                "quantity": "18.60 t",
                "certificate_no": "C19-LS-01",
                "report": {
                    "report_id": "RP-R9-C19-T-V1",
                    "report_no": "BG-C19-L-2026-001",
                    "issue_version": "V1",
                    "item": "拉伸",
                    "furnace_batch": "R9",
                    "list_code": "C19",
                    "conclusion": "合格",
                    "copies": [
                        {"copy_type": "签发联", "copy_no": "BG-C19-L-2026-001/V1", "status": "已签发"},
                        {
                            "copy_type": "副联",
                            "copy_no": "FL-T-V1",
                            "status": "已归档",
                            "actual_received_at": "2026-12-01T08:10:00+08:00",
                        },
                    ],
                },
            },
            {
                "line_no": 2,
                "item": "弯曲",
                "spec": "HRB400E Φ20",
                "quantity": "18.60 t",
                "certificate_no": "C19-WQ-01",
                "report": {
                    "report_id": "RP-R9-C19-B-V1",
                    "report_no": "BG-C19-W-2026-001",
                    "issue_version": "V1",
                    "item": "弯曲",
                    "furnace_batch": "R9",
                    "list_code": "C19",
                    "conclusion": "合格",
                },
            },
            {"line_no": 3, "item": "拉伸", "quantity": "6.40 t", "certificate_no": "C19-LS-02"},
            {"line_no": 4, "item": "弯曲", "quantity": "6.40 t", "certificate_no": "C19-WQ-02"},
        ],
    }


def r10_manifest() -> dict:
    return {
        "list": {"list_code": "C20", "furnace_batch": "R10"},
        "rows": [
            {
                "line_no": 1,
                "item": "弯曲",
                "quantity": "12 t",
                "certificate_no": "C20-WQ-01",
                "report": {
                    "report_id": "RP-R10-C20-B-V1",
                    "report_no": "BG-C19-W-2026-001",
                    "issue_version": "V1",
                    "item": "弯曲",
                    "furnace_batch": "R10",
                    "list_code": "C20",
                    "conclusion": "合格",
                },
            }
        ],
    }


def v2_report() -> dict:
    return {
        "report_id": "RP-R9-C19-B-V2",
        "report_no": "BG-C19-W-2026-001",
        "issue_version": "V2",
        "item": "弯曲",
        "furnace_batch": "R9",
        "list_code": "C19",
        "conclusion": "合格",
        "copies": [
            {"copy_type": "签发联", "copy_no": "BG-C19-W-2026-001/V2", "status": "已签发"},
            {"copy_type": "副联", "copy_no": "FL-BG-C19-W-2026-001-V2", "status": "待归档"},
        ],
    }


class C19WorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp.name) / "rebar.json"
        self.service = RebarCertificateService(self.state_path)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def import_manifest(self, manifest: dict, file_name: str = "c19.json") -> dict:
        return self.service.import_file(
            {"file_name": file_name, "content_text": json.dumps(manifest, ensure_ascii=False)}
        )

    def test_duplicate_file_reuses_receipt_and_adjacent_same_number_is_independent(self) -> None:
        first = self.import_manifest(r9_manifest())
        second = self.import_manifest(r9_manifest())
        adjacent = self.import_manifest(r10_manifest(), "r10.json")

        self.assertEqual(first["receipt_no"], second["receipt_no"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["reused_receipt_no"], first["receipt_no"])
        self.assertEqual(first["summary"]["issued_original_count"], 2)
        self.assertEqual(first["summary"]["pending_list_row_count"], 2)
        self.assertEqual(adjacent["furnace_batch"], "R10")
        self.assertEqual(adjacent["issued_originals"][0]["id"], "RP-R10-C20-B-V1")
        self.assertEqual(len(self.service.list_receipts()), 2)
        self.assertNotIn("RP-R10-C20-B-V1", {r["id"] for r in first["usable_reports"]})

    def test_g8_face_sign_then_late_counterpart_keeps_snapshot_and_separates_times(self) -> None:
        receipt = self.import_manifest(r9_manifest())
        g8 = self.service.create_g8(
            {"g8_no": "G8", "receipt_no": receipt["receipt_no"], "submitted_at": "2026-12-01T09:20:00+08:00"}
        )
        self.assertEqual([i["item"] for i in g8["items"]], ["拉伸", "弯曲"])

        self.service.register_evidence(
            "G8",
            {
                "item": "拉伸",
                "report_id": "RP-R9-C19-T-V1",
                "channel": "ORIGINAL_VERIFIED",
                "original_document_no": "BG-C19-L-2026-001/V1",
                "verifier": "顾明",
                "verified_at": "2026-12-01T09:35:00+08:00",
            },
        )
        self.service.register_evidence(
            "G8",
            {
                "item": "弯曲",
                "report_id": "RP-R9-C19-B-V1",
                "channel": "ORIGINAL_VERIFIED",
                "original_document_no": "BG-C19-W-2026-001/V1",
                "verifier": "顾明",
                "verified_at": "2026-12-01T09:50:00+08:00",
            },
        )
        voided = self.service.void_report(
            "RP-R9-C19-B-V1",
            {"reason": "弯曲 V1 作废", "occurred_at": "2026-12-01T10:15:00+08:00"},
        )
        self.assertEqual(voided["affected_g8"], ["G8"])

        returned = self.service.return_missing(
            "G8", {"reason": "弯曲 V1 作废，缺项退回", "occurred_at": "2026-12-01T10:22:00+08:00"}
        )
        self.assertEqual(returned["tasks"][0]["status"], "待复核")

        # 没有 V2 时不能现场签验。
        with self.assertRaises(WorkflowError) as ctx:
            self.service.sign_g8("G8", {"basis": "FACE_SIGNED_COPY"})
        self.assertIn("弯曲", ctx.exception.message)

        # 邻炉批同号报告不能用于 R9/G8。
        self.import_manifest(r10_manifest(), "r10.json")
        with self.assertRaises(WorkflowError) as cross:
            self.service.register_evidence(
                "G8",
                {
                    "item": "弯曲",
                    "report_id": "RP-R10-C20-B-V1",
                    "channel": "ORIGINAL_VERIFIED",
                    "verifier": "顾明",
                    "verified_at": "2026-12-01T10:00:00+08:00",
                },
            )
        self.assertEqual(cross.exception.status_code, 422)

        face_time = "2026-12-01T10:42:00+08:00"
        self.service.register_evidence(
            "G8",
            {
                "item": "弯曲",
                "report": v2_report(),
                "channel": "FACE_SIGNED_COPY",
                "original_document_no": "BG-C19-W-2026-001/V2",
                "verifier": "顾明",
                "verified_at": face_time,
                "face_verified": True,
            },
        )

        before_archive = self.service.g8_view("G8")
        bending = next(i for i in before_archive["assessment"]["items"] if i["item"] == "弯曲")
        self.assertEqual(bending["counterpart_receipt"]["status"], "待归档")
        self.assertFalse(
            before_archive["assessment"]["sign_eligibility"]["COUNTERPART_ARCHIVED"]["allowed"]
        )
        with self.assertRaises(WorkflowError) as waiting:
            self.service.sign_g8("G8", {"basis": "COUNTERPART_ARCHIVED"})
        self.assertIn("副联", waiting.exception.message)

        signed = self.service.sign_g8(
            "G8",
            {
                "sign_receipt_no": "G8-SIGN-TEST",
                "basis": "FACE_SIGNED_COPY",
                "supervisor": "沈砚",
                "signed_at": "2026-12-01T11:05:00+08:00",
            },
        )
        receipt = signed["sign_receipt"]
        self.assertTrue(receipt["batch_usable"])
        self.assertEqual(receipt["evidence_count"], 2)
        bending_snapshot = next(e for e in receipt["evidences"] if e["item"] == "弯曲")
        self.assertEqual(bending_snapshot["counterpart_at_sign"]["status"], "待归档")
        self.assertTrue(any(h["report_id"] == "RP-R9-C19-B-V1" for h in receipt["voided_history_retained"]))

        # 原单只办一次。
        with self.assertRaises(WorkflowError) as duplicate:
            self.service.sign_g8("G8", {"basis": "FACE_SIGNED_COPY"})
        self.assertEqual(duplicate.exception.status_code, 409)

        received_at = "2026-12-01T14:32:00+08:00"
        archived = self.service.archive_counterpart(
            "RP-R9-C19-B-V2",
            {
                "counterpart_issue_no": "FL-BG-C19-W-2026-001-V2",
                "actual_received_at": received_at,
                "archived_by": "何芹",
            },
        )
        self.assertEqual(archived["evidence_sync"]["original_issue_no"], "BG-C19-W-2026-001/V2")
        self.assertEqual(archived["evidence_sync"]["actual_received_at"], received_at)

        final_g8 = self.service.g8_view("G8")
        final_bending = next(i for i in final_g8["assessment"]["items"] if i["item"] == "弯曲")
        self.assertEqual(final_bending["g8_original_verification"]["verified_at"], face_time)
        self.assertEqual(final_bending["counterpart_receipt"]["status"], "已归档")
        self.assertEqual(final_bending["counterpart_receipt"]["actual_received_at"], received_at)

        stored_receipt = self.service.get_sign_receipt("G8-SIGN-TEST")
        stored_bending = next(e for e in stored_receipt["evidences"] if e["item"] == "弯曲")
        self.assertEqual(stored_bending["counterpart_at_sign"]["status"], "待归档")
        self.assertEqual(stored_receipt["basis"], "FACE_SIGNED_COPY")

        tasks = self.service.list_review_tasks()
        self.assertEqual(tasks[0]["status"], "已闭环")
        self.assertEqual(tasks[0]["replacement_report_id"], "RP-R9-C19-B-V2")

        # 新实例从磁盘恢复后，终态仍在。
        reopened = RebarCertificateService(self.state_path)
        self.assertEqual(reopened.g8_view("G8")["status"], "已签验")
        self.assertEqual(
            reopened.report_view("RP-R9-C19-B-V1")["status"], "已作废"
        )


if __name__ == "__main__":
    unittest.main()
