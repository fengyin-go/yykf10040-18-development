#!/usr/bin/env python3
"""R9/C19 钢筋证书与 G8 签验端到端场景执行器。

仅使用 Python 标准库，通过已启动的 FastAPI 服务按题述顺序执行：
重复清单/邻炉批同号报告 -> 作废弯曲 V1 -> 退回缺项 -> G8 当面验签 V2
-> 未归档副联时监理一次签验 -> 归档相符副联 -> 核对留存与证据分离。

用法：
  python3 scripts/run_c19_scenario.py \
    --base-url http://127.0.0.1:8011 \
    --fixture-dir /workspace/scenario/c19 \
    --output-dir /workspace/verification/c19
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ScenarioFailure(RuntimeError):
    pass


class Client:
    def __init__(self, base_url: str, output_dir: Path) -> None:
        self.base_url = base_url.rstrip("/")
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.steps: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []

    def check(self, name: str, condition: bool, detail: Any = "") -> bool:
        ok = bool(condition)
        self.checks.append({"name": name, "ok": ok, "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
        if not ok:
            raise ScenarioFailure(f"断言失败：{name}；{detail}")
        return ok

    def request(
        self,
        name: str,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        expected_status: int | set[int] | None = 200,
        record_body: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}{path}"
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        status = 0
        raw = ""
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                status = response.status
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            step = {"name": name, "method": method, "path": path, "error": str(exc)}
            self.steps.append(step)
            raise ScenarioFailure(f"{name} 请求失败：{exc}") from exc

        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"_raw": raw}

        expected = {expected_status} if isinstance(expected_status, int) else expected_status
        step: dict[str, Any] = {
            "name": name,
            "method": method,
            "path": path,
            "status": status,
            "response": payload,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if record_body and body is not None:
            step["request"] = body
        self.steps.append(step)
        if expected is not None and status not in expected:
            raise ScenarioFailure(
                f"{name} 期望状态 {sorted(expected)}，实际 {status}；响应：{raw[:2000]}"
            )
        return status, payload

    def upload_fixture(self, name: str, fixture_path: Path) -> dict[str, Any]:
        raw = fixture_path.read_bytes()
        body = {
            "file_name": fixture_path.name,
            "content_base64": base64.b64encode(raw).decode("ascii"),
            "operator": "检测员 周敏",
        }
        status, payload = self.request(
            name,
            "POST",
            "/api/rebar-certificates/imports",
            body,
        )
        payload["_local_file_sha256"] = hashlib.sha256(raw).hexdigest()
        payload["_local_file_bytes"] = len(raw)
        # Replace stored request body with file metadata only in transcript.
        if self.steps:
            self.steps[-1]["request"] = {
                "file_name": fixture_path.name,
                "file_bytes": len(raw),
                "file_sha256": payload["_local_file_sha256"],
                "encoding": "base64-json-upload",
            }
        return payload

    def save_results(self, final: dict[str, Any]) -> None:
        result = {
            "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "base_url": self.base_url,
            "checks": self.checks,
            "steps": self.steps,
            "final_state": final,
        }
        (self.output_dir / "run-result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        lines = [
            "# R9/C19 钢筋证书与 G8 签验场景执行结果",
            "",
            f"- 执行时间（UTC）：{result['run_at']}",
            f"- 服务地址：{self.base_url}",
            f"- 断言：{sum(1 for c in self.checks if c['ok'])}/{len(self.checks)} 通过",
            "",
            "## 关键结论",
            "",
            f"- 导入回执：`{final.get('receipt_no')}`",
            f"- G8 状态：`{final.get('g8_status')}`；签验回执：`{final.get('sign_receipt_no')}`",
            f"- 本批交用：`{final.get('batch_usable')}`（{final.get('decision')}）",
            f"- 签验时弯曲依据：{final.get('bending_basis')}",
            f"- 签验时弯曲副联状态：`{final.get('counterpart_at_sign')}`",
            f"- 最终弯曲 V2 副联状态：`{final.get('counterpart_final_status')}`",
            f"- 副联签发编号：`{final.get('counterpart_issue_no')}`；实际收件时间：`{final.get('actual_received_at')}`",
            f"- G8 原验签时间：`{final.get('face_verified_at')}`",
            f"- 作废 V1 留存：`{final.get('void_v1_status')}`",
            "",
            "## 断言明细",
            "",
        ]
        for check in self.checks:
            lines.append(f"- {'✅' if check['ok'] else '❌'} {check['name']}" + (f"：{check['detail']}" if check["detail"] else ""))
        (self.output_dir / "run-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def item_by_name(g8: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in g8["assessment"]["items"] if item["item"] == name)


def run(base_url: str, fixture_dir: Path, output_dir: Path) -> dict[str, Any]:
    client = Client(base_url, output_dir)
    original_path = fixture_dir / "C19-R9-钢筋证书清单与炉批报告.json"
    adjacent_path = fixture_dir / "R10-邻炉批同号弯曲报告.json"

    print("\n== 1. 上传 R9/C19 清单及炉批报告 ==")
    original = client.upload_fixture("上传 C19 原始清单与 R9 炉批报告", original_path)
    receipt_no = original["receipt_no"]
    client.check("首次导入生成回执", original.get("ok") is True and bool(receipt_no), receipt_no)
    client.check(
        "导入结果分列 2 份已签发原件和 2 行仅清单待补",
        original["summary"]["issued_original_count"] == 2
        and original["summary"]["pending_list_row_count"] == 2,
        json.dumps(original["summary"], ensure_ascii=False),
    )
    usable_ids = {r["id"] for r in original["usable_reports"]}
    client.check(
        "回执可找到 R9/C19 拉伸 V1 与弯曲 V1",
        {"RP-R9-C19-T-V1", "RP-R9-C19-B-V1"} <= usable_ids,
        sorted(usable_ids),
    )

    print("\n== 2. 原文件重复上传，沿用原回执 ==")
    duplicate = client.upload_fixture("重复上传同一原文件", original_path)
    client.check("重复上传被识别", duplicate.get("duplicate") is True)
    client.check(
        "重复上传沿用原导入行回执",
        duplicate.get("receipt_no") == receipt_no and duplicate.get("reused_receipt_no") == receipt_no,
        f"{duplicate.get('receipt_no')} / reused={duplicate.get('reused_receipt_no')}",
    )
    client.check(
        "重复上传不新增报告行",
        {r["id"] for r in duplicate["issued_originals"]} == usable_ids,
        sorted(r["id"] for r in duplicate["issued_originals"]),
    )

    print("\n== 3. 试用邻炉批 R10 同号报告 ==")
    adjacent = client.upload_fixture("上传邻炉批 R10 同号弯曲报告", adjacent_path)
    client.check(
        "邻炉批报告生成独立回执和独立报告",
        adjacent["furnace_batch"] == "R10"
        and adjacent["list_code"] == "C20"
        and adjacent["issued_originals"][0]["id"] == "RP-R10-C20-B-V1",
        adjacent["receipt_no"],
    )
    client.check(
        "R9/C19 回执的可用报告不含 R10 同号报告",
        all(r["furnace_batch"] == "R9" for r in original["usable_reports"]),
    )
    _, receipts_resp = client.request("查询全部导入回执", "GET", "/api/rebar-certificates/receipts")
    client.check("两次不同文件只产生两张回执", receipts_resp["total"] == 2, receipts_resp["total"])

    print("\n== 4. 钢筋验收按回执领用 C19，建立 G8 分项核证单 ==")
    _, g8_created = client.request(
        "创建 G8 核证单",
        "POST",
        "/api/rebar-certificates/g8",
        {
            "g8_no": "G8",
            "receipt_no": receipt_no,
            "acceptance_part": "R9 炉批 C19 清单 HRB400E Φ20 钢筋验收部位",
            "operator": "钢筋验收员 许岩",
            "submitted_at": "2026-12-01T09:20:00+08:00",
        },
    )
    client.check("G8 包含拉伸、弯曲两个分项", [i["item"] for i in g8_created["items"]] == ["拉伸", "弯曲"])

    print("\n== 5. 核证拉伸 V1 与原弯曲 V1 ==")
    _, tensile_ev = client.request(
        "G8 登记拉伸 V1 原件核证",
        "POST",
        "/api/rebar-certificates/g8/G8/evidence",
        {
            "item": "拉伸",
            "report_id": "RP-R9-C19-T-V1",
            "channel": "ORIGINAL_VERIFIED",
            "original_document_no": "BG-C19-L-2026-001/V1",
            "verifier": "核证员 顾明",
            "verified_at": "2026-12-01T09:35:00+08:00",
            "note": "拉伸 V1 的原件已核证",
        },
    )
    client.check("拉伸 V1 核证成功", tensile_ev["evidence"]["verification_result"] == "原件核证合格")

    _, bending_v1_ev = client.request(
        "G8 登记弯曲 V1 原报告",
        "POST",
        "/api/rebar-certificates/g8/G8/evidence",
        {
            "item": "弯曲",
            "report_id": "RP-R9-C19-B-V1",
            "channel": "ORIGINAL_VERIFIED",
            "original_document_no": "BG-C19-W-2026-001/V1",
            "verifier": "核证员 顾明",
            "verified_at": "2026-12-01T09:50:00+08:00",
            "note": "弯曲 V1 提交分项核证，随后被检测报告作废",
        },
    )
    client.check("弯曲 V1 曾登记到 G8", bending_v1_ev["evidence"]["report_id"] == "RP-R9-C19-B-V1")

    print("\n== 6. 检测报告作废弯曲 V1 ==")
    _, voided = client.request(
        "作废 R9 弯曲 V1",
        "POST",
        "/api/rebar-certificates/reports/RP-R9-C19-B-V1/void",
        {
            "operator": "检测报告复核员 韩松",
            "reason": "弯曲 V1 复核作废，不得作为 R9/C19 本次钢筋验收依据",
            "occurred_at": "2026-12-01T10:15:00+08:00",
        },
    )
    client.check("弯曲 V1 状态为已作废并保留原因", voided["report"]["status"] == "已作废" and bool(voided["report"]["void_reason"]))
    client.check("作废联动影响 G8", voided["affected_g8"] == ["G8"], voided["affected_g8"])

    _, g8_after_void = client.request("读取作废后的 G8 评估", "GET", "/api/rebar-certificates/g8/G8")
    bending_after_void = item_by_name(g8_after_void["item"], "弯曲")
    client.check(
        "G8 弯曲项识别 V1 已失效",
        bending_after_void["state"] == "invalid"
        and bending_after_void["current_evidence"]["report"]["status"] == "已作废",
        bending_after_void["reasons"],
    )

    print("\n== 7. 弯曲无可用证据，缺项退回检测报告待复核 ==")
    _, returned = client.request(
        "G8 退回弯曲缺项",
        "POST",
        "/api/rebar-certificates/g8/G8/return-missing",
        {
            "operator": "钢筋验收员 许岩",
            "occurred_at": "2026-12-01T10:22:00+08:00",
            "reason": "R9/C19 弯曲 V1 已作废，弯曲分项暂无可用证据，送检测报告待复核",
        },
    )
    task = returned["tasks"][0]
    client.check(
        "生成待复核退回任务且指向作废 V1",
        task["status"] == "待复核" and task["item"] == "弯曲" and "RP-R9-C19-B-V1" in task["missing_report_ids"],
        task["task_no"],
    )

    print("\n== 8. 登记送检员带来的弯曲 V2 当面验签签发联 ==")
    v2_report = {
        "report_id": "RP-R9-C19-B-V2",
        "report_no": "BG-C19-W-2026-001",
        "report_code": "C19-W",
        "issue_version": "V2",
        "item": "弯曲",
        "spec": "HRB400E Φ20",
        "furnace_batch": "R9",
        "list_code": "C19",
        "conclusion": "合格",
        "result_summary": "换发 V2：弯曲试验合格，签名与印章当面核验相符",
        "issuer": "市建工检测试验室",
        "issued_at": "2026-12-01T10:28:00+08:00",
        "status": "有效",
        "copies": [
            {
                "copy_type": "签发联",
                "copy_no": "BG-C19-W-2026-001/V2",
                "status": "已签发",
                "issued_at": "2026-12-01T10:28:00+08:00",
            },
            {
                "copy_type": "副联",
                "copy_no": "FL-BG-C19-W-2026-001-V2",
                "counterpart_issue_no": "FL-BG-C19-W-2026-001-V2",
                "issue_no": "BG-C19-W-2026-001/V2",
                "status": "待归档",
            },
        ],
    }
    face_time = "2026-12-01T10:42:00+08:00"
    _, face = client.request(
        "G8 登记并当面验签弯曲 V2 签发联",
        "POST",
        "/api/rebar-certificates/g8/G8/evidence",
        {
            "item": "弯曲",
            "report": v2_report,
            "channel": "FACE_SIGNED_COPY",
            "original_document_no": "BG-C19-W-2026-001/V2",
            "verifier": "核证员 顾明",
            "verified_at": face_time,
            "face_verified": True,
            "face_checks": {"signature": "相符", "seal": "相符", "document_no": "BG-C19-W-2026-001/V2"},
            "note": "送检员从试验室带来已签发弯曲 V2 签发联，核证员当面验签并登记原件编号、炉批和验签时间",
        },
    )
    client.check("V2 签发联验签登记成功", face["evidence"]["verification_result"] == "当面验签相符")

    _, g8_pre = client.request("读取副联归档前 G8 取证视图", "GET", "/api/rebar-certificates/g8/G8")
    bending_pre = item_by_name(g8_pre["item"], "弯曲")
    tensile_pre = item_by_name(g8_pre["item"], "拉伸")
    client.check("弯曲 V2 当前状态 ready", bending_pre["state"] == "ready")
    client.check(
        "G8 原验签时间单独保留",
        bending_pre["g8_original_verification"]["verified_at"] == face_time
        and bending_pre["g8_original_verification"]["original_document_no"] == "BG-C19-W-2026-001/V2",
    )
    client.check(
        "副联仍显示待归档",
        bending_pre["counterpart_receipt"]["status"] == "待归档",
        bending_pre["counterpart_receipt"],
    )
    eligibility = g8_pre["item"]["assessment"]["sign_eligibility"]
    client.check("现场签发联通道允许签验", eligibility["FACE_SIGNED_COPY"]["allowed"] is True)
    client.check(
        "等副联对齐通道在归档前被阻止",
        eligibility["COUNTERPART_ARCHIVED"]["allowed"] is False
        and any("副联尚未归档" in x for x in eligibility["COUNTERPART_ARCHIVED"]["blockers"]),
        eligibility["COUNTERPART_ARCHIVED"]["blockers"],
    )
    missing_pre = g8_pre["item"]["assessment"]["actual_missing_documents"]
    client.check(
        "检测报告实际缺件仅为 R9 弯曲 V2 副联",
        len(missing_pre) == 1
        and missing_pre[0]["type"] == "counterpart_pending"
        and missing_pre[0]["report_id"] == "RP-R9-C19-B-V2",
        missing_pre,
    )
    client.check("拉伸 V1 取证完整", tensile_pre["state"] == "ready" and tensile_pre["counterpart_receipt"]["status"] == "已归档")

    print("\n== 9. 未归档副联时，先验证‘等副联’通道不可签 ==")
    status, blocked = client.request(
        "尝试按副联对齐通道签验（应拒绝）",
        "POST",
        "/api/rebar-certificates/g8/G8/sign",
        {
            "basis": "COUNTERPART_ARCHIVED",
            "supervisor": "监理工程师 沈砚",
            "signed_at": "2026-12-01T10:50:00+08:00",
        },
        expected_status=409,
    )
    client.check("副联未归档时等待通道被拒绝", status == 409 and "副联" in blocked.get("detail", ""), blocked.get("detail"))

    print("\n== 10. 监理仅从 G8 用 V2 签发联提交一次签验 ==")
    sign_time = "2026-12-01T11:05:00+08:00"
    _, signed = client.request(
        "监理从 G8 提交现场签验",
        "POST",
        "/api/rebar-certificates/g8/G8/sign",
        {
            "sign_receipt_no": "G8-SIGN-R9-C19-001",
            "basis": "FACE_SIGNED_COPY",
            "supervisor": "监理工程师 沈砚",
            "signed_at": sign_time,
            "note": "副联尚未归档；工地准许以当面验签原件办理签验，监理仍只从 G8 提交一次",
        },
    )
    receipt = signed["sign_receipt"]
    evidence_by_item = {e["item"]: e for e in receipt["evidences"]}
    client.check("签验成功且本批可交用", signed["ok"] is True and receipt["batch_usable"] is True and "交用" in receipt["decision"])
    client.check("签验回执分别列明两项证据", receipt["evidence_count"] == 2 and set(evidence_by_item) == {"拉伸", "弯曲"})
    te = evidence_by_item["拉伸"]
    be = evidence_by_item["弯曲"]
    client.check(
        "回执保留原拉伸 V1 依据",
        te["report_id"] == "RP-R9-C19-T-V1"
        and te["issue_version"] == "V1"
        and te["g8_original_verification"]["result"] == "原件核证合格",
    )
    client.check(
        "回执弯曲证据为 R9 V2 当面验签签发联",
        be["report_id"] == "RP-R9-C19-B-V2"
        and be["furnace_batch"] == "R9"
        and be["channel"] == "FACE_SIGNED_COPY"
        and be["g8_original_verification"]["verified_at"] == face_time,
    )
    client.check(
        "签验快照中弯曲副联照常为待归档",
        be["counterpart_at_sign"]["status"] == "待归档"
        and receipt["counterpart_state_at_sign"]["弯曲"] == "待归档",
    )
    client.check(
        "作废弯曲 V1 作为历史列入签验回执",
        any(h["report_id"] == "RP-R9-C19-B-V1" for h in receipt["voided_history_retained"]),
        receipt["voided_history_retained"],
    )

    print("\n== 11. 原单只办一次，重复签验被拒绝 ==")
    status, duplicate_sign = client.request(
        "重复提交 G8 签验（应拒绝）",
        "POST",
        "/api/rebar-certificates/g8/G8/sign",
        {"basis": "FACE_SIGNED_COPY", "supervisor": "监理工程师 沈砚", "signed_at": sign_time},
        expected_status=409,
    )
    client.check("重复签验返回 409 且说明原单只办一次", status == 409 and "只办一次" in duplicate_sign.get("detail", ""), duplicate_sign.get("detail"))

    print("\n== 12. 邻炉批 R10 同号副联另行归档 ==")
    _, r10_archive = client.request(
        "归档 R10 邻炉批同号副联",
        "POST",
        "/api/rebar-certificates/reports/RP-R10-C20-B-V1/archive-counterpart",
        {
            "counterpart_issue_no": "FL-R10-BG-C19-W-2026-001-V1",
            "actual_received_at": "2026-12-01T12:40:00+08:00",
            "archived_by": "检测报告归档员 何芹",
            "note": "邻炉批 R10 的同号副联另行归档，不进入 G8/R9",
        },
    )
    client.check("R10 副联归档成功且不关联 G8", r10_archive["report"]["copies"]["副联"]["status"] == "已归档" and r10_archive["affected_g8"] == [])

    print("\n== 13. 单独归档相符的 R9 弯曲 V2 副联 ==")
    received_at = "2026-12-01T14:32:00+08:00"
    counterpart_no = "FL-BG-C19-W-2026-001-V2"
    _, r9_archive = client.request(
        "归档 R9/C19 弯曲 V2 相符副联",
        "POST",
        "/api/rebar-certificates/reports/RP-R9-C19-B-V2/archive-counterpart",
        {
            "counterpart_issue_no": counterpart_no,
            "actual_received_at": received_at,
            "archived_by": "检测报告归档员 何芹",
            "note": "归档副联迟到；按原签发编号 BG-C19-W-2026-001/V2 归档并同步收件时间",
        },
    )
    sync = r9_archive["evidence_sync"]
    client.check(
        "归档同步携带原签发编号、副联编号和实际收件时间",
        sync["original_issue_no"] == "BG-C19-W-2026-001/V2"
        and sync["counterpart_issue_no"] == counterpart_no
        and sync["actual_received_at"] == received_at,
        sync,
    )
    client.check("R9 V2 归档联动 G8", r9_archive["affected_g8"] == ["G8"])

    print("\n== 14. 归档后核对 G8 当前取证列表与不可变签验回执 ==")
    _, g8_final_resp = client.request("读取最终 G8 取证视图", "GET", "/api/rebar-certificates/g8/G8")
    g8_final = g8_final_resp["item"]
    bending_final = item_by_name(g8_final, "弯曲")
    tensile_final = item_by_name(g8_final, "拉伸")
    client.check("G8 最终状态为已签验/允许交用", g8_final["status"] == "已签验" and g8_final["batch_disposition"] == "允许交用")
    client.check("归档后 G8 无未决实际缺件", g8_final["assessment"]["actual_missing_documents"] == [])
    client.check(
        "取证列表分开显示 G8 原验签时间与副联实收",
        bending_final["g8_original_verification"]["verified_at"] == face_time
        and bending_final["counterpart_receipt"]["status"] == "已归档"
        and bending_final["counterpart_receipt"]["actual_received_at"] == received_at
        and bending_final["counterpart_receipt"]["counterpart_issue_no"] == counterpart_no,
        {
            "g8": bending_final["g8_original_verification"],
            "counterpart": bending_final["counterpart_receipt"],
        },
    )
    client.check("原拉伸依据仍为 ready 且副联已归档", tensile_final["state"] == "ready" and tensile_final["counterpart_receipt"]["status"] == "已归档")

    _, stored_receipt_resp = client.request("读取 G8 正式签验回执", "GET", "/api/rebar-certificates/g8/G8/sign-receipt")
    stored_receipt = stored_receipt_resp["item"]
    stored_bending = next(e for e in stored_receipt["evidences"] if e["item"] == "弯曲")
    client.check(
        "签验回执仍固定在现场依据：副联待归档、验签时间不变",
        stored_receipt["sign_receipt_no"] == "G8-SIGN-R9-C19-001"
        and stored_receipt["basis"] == "FACE_SIGNED_COPY"
        and stored_receipt["signed_at"] == sign_time
        and stored_bending["counterpart_at_sign"]["status"] == "待归档"
        and stored_bending["g8_original_verification"]["verified_at"] == face_time,
    )

    _, report_v1 = client.request("读取作废弯曲 V1 留存", "GET", "/api/rebar-certificates/reports/RP-R9-C19-B-V1")
    _, report_v2 = client.request("读取最终弯曲 V2 双联状态", "GET", "/api/rebar-certificates/reports/RP-R9-C19-B-V2")
    v2 = report_v2["item"]
    client.check("作废 V1 原记录保留", report_v1["item"]["status"] == "已作废" and len(report_v1["item"]["history"]) >= 2)
    client.check(
        "V2 现场签发联留存为验签证据",
        v2["copies"]["签发联"]["status"] == "现场验签留存"
        and v2["copies"]["签发联"]["face_verified_at"] == face_time,
    )
    client.check(
        "V2 最终副联按原编号归档",
        v2["copies"]["副联"]["status"] == "已归档"
        and v2["copies"]["副联"]["issue_no"] == "BG-C19-W-2026-001/V2"
        and v2["archive_sync"]["actual_received_at"] == received_at,
    )

    _, tasks_resp = client.request("读取复核任务最终状态", "GET", "/api/rebar-certificates/review-tasks")
    task_final = tasks_resp["items"][0]
    client.check(
        "退回任务经 V2 补证和副联归档后闭环",
        task_final["status"] == "已闭环" and task_final["replacement_report_id"] == "RP-R9-C19-B-V2",
        task_final,
    )

    _, final_receipt = client.request("读取最终 C19 导入回执", "GET", f"/api/rebar-certificates/receipts/{receipt_no}")
    final_receipt = final_receipt
    final_usable = {r["id"] for r in final_receipt["usable_reports"]}
    client.check(
        "最终回执可交验视图包含原拉伸 V1 与换发弯曲 V2，不含作废 V1/R10",
        final_usable == {"RP-R9-C19-T-V1", "RP-R9-C19-B-V2"},
        sorted(final_usable),
    )
    client.check("仅数量与编号的 Φ16 待补行继续待补", len(final_receipt["pending_list_rows"]) == 2)

    final_state = {
        "receipt_no": receipt_no,
        "g8_status": g8_final["status"],
        "sign_receipt_no": stored_receipt["sign_receipt_no"],
        "batch_usable": stored_receipt["batch_usable"],
        "decision": stored_receipt["decision"],
        "bending_basis": stored_bending["evidence_kind"],
        "counterpart_at_sign": stored_bending["counterpart_at_sign"]["status"],
        "counterpart_final_status": bending_final["counterpart_receipt"]["status"],
        "counterpart_issue_no": counterpart_no,
        "actual_received_at": received_at,
        "face_verified_at": face_time,
        "void_v1_status": report_v1["item"]["status"],
        "final_usable_reports": sorted(final_usable),
        "pending_list_rows": len(final_receipt["pending_list_rows"]),
    }
    client.save_results(final_state)
    print("\n== 场景全部断言通过 ==")
    print(json.dumps(final_state, ensure_ascii=False, indent=2))
    print(f"\n完整结果：{output_dir / 'run-result.json'}")
    print(f" Markdown 报告：{output_dir / 'run-report.md'}")
    return final_state


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--fixture-dir", default="/workspace/scenario/c19")
    parser.add_argument("--output-dir", default="/workspace/verification/c19")
    args = parser.parse_args()
    try:
        run(args.base_url, Path(args.fixture_dir), Path(args.output_dir))
    except ScenarioFailure as exc:
        print(f"\n场景执行失败：{exc}", file=sys.stderr)
        # Try to save whatever transcript exists through a lightweight client?
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"\n未预期错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
