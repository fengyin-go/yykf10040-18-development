<template>
  <section class="page cert-page" data-testid="rebar-certificate-page">
    <header class="page-head">
      <div>
        <h2>钢筋证书回执与 G8 核证</h2>
        <p class="page-desc">
          上传 C19 钢筋证书清单并导入炉批报告，领取可追溯回执；G8 分项核证、当面验签、监理一次签验和副联归档在此分列留存。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="cert-refresh" type="button" :disabled="loading" @click="reload">
          {{ loading ? '刷新中…' : '刷新取证列表' }}
        </button>
      </div>
    </header>

    <div v-if="errorMessage" class="error-text cert-error" data-testid="cert-error">{{ errorMessage }}</div>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <section class="panel upload-panel">
      <h3>证书清单 / 炉批报告上传</h3>
      <p class="muted">
        支持 JSON 清单包或 CSV 清单。原文件按 SHA-256 幂等：重复上传沿用原导入行回执；邻炉批同号报告按“炉批 + 清单 + 项目 + 编号 + 版本”独立识别。
      </p>
      <div class="upload-row">
        <input
          ref="fileInput"
          type="file"
          accept=".json,.csv,application/json,text/csv"
          data-testid="cert-file-input"
          @change="onFileChange"
        />
        <button
          class="btn primary"
          data-testid="cert-upload"
          type="button"
          :disabled="!selectedFile || uploading"
          @click="uploadFile"
        >
          {{ uploading ? '导入中…' : '上传并领取回执' }}
        </button>
      </div>
      <p v-if="lastUpload" class="upload-result" data-testid="last-upload">
        最近回执：<strong>{{ lastUpload.receipt_no }}</strong>
        <span v-if="lastUpload.duplicate">（原文件重复，沿用原回执）</span>
        <span v-else>（{{ lastUpload.summary?.issued_original_count ?? 0 }} 份已签发原件，
          {{ lastUpload.summary?.pending_list_row_count ?? 0 }} 行仅清单待补）</span>
      </p>
    </section>

    <template v-if="snapshot">
      <section class="panel">
        <div class="section-title-row">
          <h3>证书导入回执</h3>
          <span class="muted">回执中的当前可用报告会随作废/补证状态更新</span>
        </div>
        <div class="table-scroll">
          <table class="data-table" data-testid="receipt-table">
            <thead>
              <tr>
                <th>回执号</th>
                <th>清单 / 炉批</th>
                <th>源文件</th>
                <th>上传时间</th>
                <th>已签发原件</th>
                <th>仅清单待补</th>
                <th>重复上传</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="receipt in snapshot.receipts" :key="receipt.receipt_no" :data-testid="`receipt-${receipt.receipt_no}`">
                <td class="mono">{{ receipt.receipt_no }}</td>
                <td>{{ receipt.list_code }} / {{ receipt.furnace_batch }}</td>
                <td>{{ receipt.source_file_name }}</td>
                <td>{{ fmt(receipt.uploaded_at) }}</td>
                <td>{{ receipt.summary?.issued_original_count ?? receipt.issued_report_ids?.length ?? 0 }}</td>
                <td>{{ receipt.summary?.pending_list_row_count ?? receipt.pending_list_rows?.length ?? 0 }}</td>
                <td>{{ receipt.duplicate_upload_count ?? 0 }}</td>
                <td><span class="badge neutral">{{ receipt.status }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-for="receipt in snapshot.receipts" :key="`detail-${receipt.receipt_no}`" class="receipt-detail">
          <h4>{{ receipt.receipt_no }} 导入分列</h4>
          <div class="two-col">
            <div>
              <h5>已签发原件</h5>
              <ul class="line-list">
                <li v-for="report in receipt.issued_originals ?? []" :key="report.id">
                  <span class="badge" :class="report.status === '有效' ? 'ok' : 'bad'">{{ report.status }}</span>
                  <strong>{{ report.item }} {{ report.issue_version }}</strong>
                  <span class="mono">{{ report.report_no }}/{{ report.issue_version }}</span>
                  <span>炉批 {{ report.furnace_batch }}</span>
                </li>
                <li v-if="!(receipt.issued_originals ?? []).length" class="muted">无</li>
              </ul>
            </div>
            <div>
              <h5>仅有数量与编号的待补行</h5>
              <ul class="line-list">
                <li v-for="row in receipt.pending_list_rows ?? []" :key="`${row.line_no}-${row.certificate_no}`">
                  <span class="badge warn">待补</span>
                  <strong>{{ row.item }}</strong>
                  <span>{{ row.spec }}</span>
                  <span>数量 {{ row.quantity }}</span>
                  <span class="mono">编号 {{ row.certificate_no }}</span>
                </li>
                <li v-if="!(receipt.pending_list_rows ?? []).length" class="muted">无</li>
              </ul>
            </div>
          </div>
        </div>
      </section>

      <section class="panel">
        <div class="section-title-row">
          <h3>炉批报告与双联留存</h3>
          <span class="muted">G8 只认目标炉批 R9/C19 的有效原件；邻炉批同号报告独立归档</span>
        </div>
        <div class="table-scroll">
          <table class="data-table" data-testid="report-table">
            <thead>
              <tr>
                <th>报告 ID</th>
                <th>炉批 / 清单</th>
                <th>项目 / 版本</th>
                <th>报告编号</th>
                <th>结论</th>
                <th>报告状态</th>
                <th>签发联</th>
                <th>副联</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="report in snapshot.reports" :key="report.id" :data-testid="`report-row-${report.id}`">
                <td class="mono">{{ report.id }}</td>
                <td>{{ report.furnace_batch }} / {{ report.list_code }}</td>
                <td>{{ report.item }} / {{ report.issue_version }}</td>
                <td class="mono">{{ report.report_no }}</td>
                <td>{{ report.conclusion }}</td>
                <td>
                  <span class="badge" :class="report.status === '有效' ? 'ok' : 'bad'">{{ report.status }}</span>
                  <div v-if="report.void_reason" class="muted small">{{ report.void_reason }}</div>
                </td>
                <td>
                  <span class="badge" :class="copyBadgeClass(report.copies?.['签发联']?.status)">{{ report.copies?.['签发联']?.status || '—' }}</span>
                  <div class="muted small">{{ fmt(report.copies?.['签发联']?.face_verified_at) }}</div>
                </td>
                <td>
                  <span class="badge" :class="copyBadgeClass(report.copies?.['副联']?.status)">{{ report.copies?.['副联']?.status || '待归档' }}</span>
                  <div class="muted small">实收 {{ fmt(report.copies?.['副联']?.actual_received_at) }}</div>
                </td>
                <td class="row-actions">
                  <button
                    v-if="report.status === '有效'"
                    class="link danger"
                    :data-testid="`void-${report.id}`"
                    type="button"
                    @click="voidReport(report)"
                  >作废</button>
                  <button
                    v-if="report.copies?.['副联']?.status !== '已归档'"
                    class="link"
                    :data-testid="`archive-${report.id}`"
                    type="button"
                    @click="archiveCounterpart(report)"
                  >归档副联</button>
                  <span v-if="report.status !== '有效' && report.copies?.['副联']?.status === '已归档'" class="muted">历史留存</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="panel">
        <h3>G8 分项核证与签验回执</h3>
        <article
          v-for="order in snapshot.g8_orders"
          :key="order.g8_no"
          class="g8-card"
          :data-testid="`g8-${order.g8_no}`"
        >
          <header class="g8-head">
            <div>
              <h4>{{ order.g8_no }} · {{ order.batch_no }}/{{ order.list_code }}</h4>
              <p class="muted">{{ order.acceptance_part }}；领用回执 {{ order.receipt_no }}；经办人 {{ order.operator }}</p>
            </div>
            <div class="badge-row">
              <span class="badge" :class="g8StatusClass(order.status)">{{ order.status }}</span>
              <span v-if="order.batch_disposition" class="badge ok">{{ order.batch_disposition }}</span>
            </div>
          </header>

          <div class="table-scroll">
            <table class="data-table g8-item-table">
              <thead>
                <tr>
                  <th>分项</th>
                  <th>证据状态</th>
                  <th>G8 原核证/验签时间</th>
                  <th>原件编号 / 验签人</th>
                  <th>副联签发编号与实收</th>
                  <th>阻断或说明</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in order.assessment?.items ?? []" :key="item.item">
                  <td><strong>{{ item.item }}</strong></td>
                  <td><span class="badge" :class="itemStateClass(item.state)">{{ itemStateLabel(item.state) }}</span></td>
                  <td>
                    <div>{{ item.g8_original_verification?.result || '—' }}</div>
                    <div class="muted small">{{ fmt(item.g8_original_verification?.verified_at) }}</div>
                  </td>
                  <td>
                    <div class="mono">{{ item.g8_original_verification?.original_document_no || '—' }}</div>
                    <div class="muted small">{{ item.g8_original_verification?.verifier || '—' }}</div>
                  </td>
                  <td>
                    <span class="badge" :class="copyBadgeClass(item.counterpart_receipt?.status)">
                      {{ item.counterpart_receipt?.status || '—' }}
                    </span>
                    <div class="mono small">{{ fmt(item.counterpart_receipt?.counterpart_issue_no || item.counterpart_receipt?.issue_no) }}</div>
                    <div class="muted small">实际收件：{{ fmt(item.counterpart_receipt?.actual_received_at) }}</div>
                    <div class="muted small">归档时间：{{ fmt(item.counterpart_receipt?.archived_at) }}</div>
                  </td>
                  <td>
                    <span v-if="item.reasons?.length" class="error-text small">{{ item.reasons.join('；') }}</span>
                    <span v-else class="muted small">证据可用；G8 时间与副联实收分列保存</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-if="order.assessment?.actual_missing_documents?.length" class="gap-box" data-testid="g8-missing">
            <strong>检测报告实际缺件：</strong>
            <span v-for="gap in order.assessment.actual_missing_documents" :key="`${gap.type}-${gap.report_id}`">
              {{ gap.item }} {{ gap.issue_version }}：{{ gap.detail }}（{{ gap.report_id }}）；
            </span>
          </div>

          <details v-if="order.sign_receipt" class="sign-details" data-testid="sign-receipt">
            <summary>
              签验回执 {{ order.sign_receipt.sign_receipt_no }} ·
              {{ order.sign_receipt.supervisor }} · {{ fmt(order.sign_receipt.signed_at) }} ·
              {{ order.sign_receipt.basis_label }}
            </summary>
            <p class="sign-decision">{{ order.sign_receipt.decision }}</p>
            <div class="table-scroll">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>证据项</th>
                    <th>依据</th>
                    <th>原件编号</th>
                    <th>G8 验签时间</th>
                    <th>签验时副联状态（快照）</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="evidence in order.sign_receipt.evidences" :key="evidence.evidence_id">
                    <td>{{ evidence.item }}</td>
                    <td>{{ evidence.evidence_kind }}<div class="muted small">{{ evidence.report_id }}</div></td>
                    <td class="mono">{{ evidence.original_document_no }}</td>
                    <td>{{ fmt(evidence.g8_original_verification?.verified_at) }}<div class="muted small">{{ evidence.g8_original_verification?.verifier }}</div></td>
                    <td>
                      <span class="badge" :class="copyBadgeClass(evidence.counterpart_at_sign?.status)">
                        {{ evidence.counterpart_at_sign?.status }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="order.sign_receipt.voided_history_retained?.length" class="history-box">
              已作废历史保留：
              <span v-for="voidItem in order.sign_receipt.voided_history_retained" :key="voidItem.report_id">
                {{ voidItem.report_id }}（{{ voidItem.issue_version }}，{{ voidItem.void_reason }}）；
              </span>
            </div>
          </details>
        </article>
      </section>

      <section class="panel">
        <h3>缺项退回与复核任务</h3>
        <div class="table-scroll">
          <table class="data-table" data-testid="task-table">
            <thead>
              <tr><th>任务号</th><th>G8</th><th>分项</th><th>状态</th><th>原因</th><th>退回时间</th><th>闭环</th></tr>
            </thead>
            <tbody>
              <tr v-for="task in snapshot.review_tasks" :key="task.task_no">
                <td class="mono">{{ task.task_no }}</td>
                <td>{{ task.g8_no }}</td>
                <td>{{ task.item }}</td>
                <td><span class="badge" :class="taskStatusClass(task.status)">{{ task.status }}</span></td>
                <td>{{ task.reason }}</td>
                <td>{{ fmt(task.returned_at) }}</td>
                <td>{{ fmt(task.closed_at || task.resolved_at) }}</td>
              </tr>
              <tr v-if="!snapshot.review_tasks.length"><td colspan="7" class="empty-state">暂无退回任务</td></tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { rebarCertificateApi, type WorkflowJson, type WorkflowSnapshot } from '@/api/rebar-certificate'

const snapshot = ref<WorkflowSnapshot | null>(null)
const loading = ref(false)
const uploading = ref(false)
const errorMessage = ref('')
const selectedFile = ref<File | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const lastUpload = ref<WorkflowJson | null>(null)

const stats = computed(() => {
  const data = snapshot.value
  const pendingRows = data?.receipts.reduce((sum, receipt) => sum + Number(receipt.pending_list_rows?.length ?? receipt.summary?.pending_list_row_count ?? 0), 0) ?? 0
  const signed = data?.sign_receipts.length ?? 0
  const closedTasks = data?.review_tasks.filter((task) => task.status === '已闭环').length ?? 0
  return [
    { label: '导入回执', value: data?.receipts.length ?? 0 },
    { label: '炉批报告', value: data?.reports.length ?? 0 },
    { label: '清单待补行', value: pendingRows },
    { label: 'G8 签验回执', value: signed },
    { label: '复核闭环任务', value: closedTasks },
  ]
})

function fmt(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  selectedFile.value = input.files && input.files.length > 0 ? input.files[0] : null
}

async function reload() {
  loading.value = true
  errorMessage.value = ''
  try {
    snapshot.value = await rebarCertificateApi.snapshot()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '证书工作流读取失败'
  } finally {
    loading.value = false
  }
}

async function uploadFile() {
  if (!selectedFile.value) return
  uploading.value = true
  errorMessage.value = ''
  try {
    lastUpload.value = await rebarCertificateApi.uploadFile(selectedFile.value)
    selectedFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '证书文件上传失败'
  } finally {
    uploading.value = false
  }
}

async function voidReport(report: WorkflowJson) {
  const reason = window.prompt(`请输入 ${report.id}（${report.item} ${report.issue_version}）作废原因：`, '检测报告复核作废，不得继续作为验收依据')
  if (!reason || !reason.trim()) return
  try {
    await rebarCertificateApi.voidReport(report.id, reason.trim())
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '作废失败'
  }
}

async function archiveCounterpart(report: WorkflowJson) {
  const currentNo = report.copies?.['副联']?.counterpart_issue_no || report.copies?.['副联']?.copy_no || ''
  const counterpartIssueNo = window.prompt('副联签发编号（留空则按原报告编号生成）：', String(currentNo || ''))
  if (counterpartIssueNo === null) return
  const receivedAt = window.prompt('副联实际收件时间（ISO 8601；留空使用服务器时间）：', new Date().toISOString())
  if (receivedAt === null) return
  try {
    await rebarCertificateApi.archiveCounterpart(report.id, {
      counterpart_issue_no: counterpartIssueNo.trim() || undefined,
      actual_received_at: receivedAt.trim() || undefined,
    })
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '副联归档失败'
  }
}

function badgeClass(status: unknown): string {
  const text = String(status ?? '')
  if (['有效', '已归档', '已签验', '已闭环', 'ready', '现场验签留存'].includes(text)) return 'ok'
  if (['已作废', 'invalid', 'missing'].includes(text)) return 'bad'
  if (['待归档', '待复核', '缺项待复核', '待补', '核证中'].includes(text)) return 'warn'
  return 'neutral'
}

function copyBadgeClass(status: unknown): string {
  return badgeClass(status)
}

function g8StatusClass(status: unknown): string {
  return badgeClass(status)
}

function itemStateClass(state: unknown): string {
  return badgeClass(state)
}

function itemStateLabel(state: unknown): string {
  if (state === 'ready') return '证据可用'
  if (state === 'invalid') return '报告失效'
  if (state === 'missing') return '缺少证据'
  return String(state ?? '—')
}

function taskStatusClass(status: unknown): string {
  return badgeClass(status)
}

onMounted(reload)
</script>

<style scoped>
.cert-page { max-width: 100%; }
.cert-error { margin: 10px 0; padding: 10px 12px; background: #fef3f2; border: 1px solid #fecdca; border-radius: 8px; }
.panel { background: transparent; margin: 18px 0; }
.upload-panel, .receipt-detail, .g8-card, .sign-details {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px;
  margin-top: 12px;
}
.upload-row { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-top: 12px; }
.upload-row input[type='file'] { max-width: 420px; font-size: 13px; }
.upload-result { margin: 12px 0 0; font-size: 13px; color: #173c32; }
.section-title-row { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
h3 { margin: 8px 0 12px; font-size: 18px; }
h4 { margin: 0; font-size: 16px; }
h5 { margin: 0 0 8px; font-size: 13px; color: #344e40; }
.muted { color: var(--muted); }
.small { font-size: 12px; line-height: 1.5; }
.mono { font-family: 'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; white-space: nowrap; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; line-height: 1.6; background: #eef2f0; color: #42564d; white-space: nowrap; }
.badge.ok { background: #e7f6ec; color: #176c3a; }
.badge.bad { background: #fdecec; color: #b42318; }
.badge.warn { background: #fff4e0; color: #9a5b08; }
.badge.neutral { background: #eef2f0; color: #42564d; }
.danger { color: #b42318; }
.receipt-detail { padding: 14px; }
.two-col { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 18px; }
.line-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 8px; }
.line-list li { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; font-size: 13px; background: #fbfcfb; }
.g8-card { margin-bottom: 16px; }
.g8-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; flex-wrap: wrap; margin-bottom: 12px; }
.badge-row { display: flex; gap: 8px; flex-wrap: wrap; }
.g8-item-table td { vertical-align: top; }
.gap-box { margin-top: 12px; padding: 10px 12px; border-radius: 8px; background: #fff4e0; color: #7a4a07; font-size: 13px; line-height: 1.7; }
.sign-details { margin-top: 12px; padding: 12px; background: #f8faf8; }
.sign-details summary { cursor: pointer; font-size: 13px; font-weight: 600; color: #173c32; }
.sign-decision { margin: 12px 0; font-size: 14px; font-weight: 600; color: #173c32; }
.history-box { margin-top: 10px; padding: 10px; border-left: 3px solid #b42318; background: #fdecec; color: #7a271a; font-size: 12px; line-height: 1.7; border-radius: 6px; }
@media (max-width: 720px) {
  .upload-row input[type='file'] { max-width: 100%; }
  .g8-head { flex-direction: column; }
}
</style>
