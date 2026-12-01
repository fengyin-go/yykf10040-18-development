/** 钢筋证书导入回执与 G8 核证工作流接口。 */
import { request } from './client'

export type WorkflowJson = Record<string, any>

export interface WorkflowSnapshot {
  ok: boolean
  state_path: string
  receipts: WorkflowJson[]
  reports: WorkflowJson[]
  g8_orders: WorkflowJson[]
  sign_receipts: WorkflowJson[]
  review_tasks: WorkflowJson[]
  events: WorkflowJson[]
}

async function readJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const payload = (await response.json()) as T & { detail?: string; message?: string }
  if (!response.ok) {
    throw new Error(payload.detail || payload.message || `接口返回 ${response.status}`)
  }
  return payload
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result || '')
      const comma = result.indexOf(',')
      resolve(comma >= 0 ? result.slice(comma + 1) : result)
    }
    reader.onerror = () => reject(reader.error || new Error('文件读取失败'))
    reader.readAsDataURL(file)
  })
}

export const rebarCertificateApi = {
  snapshot(): Promise<WorkflowSnapshot> {
    return readJson<WorkflowSnapshot>('/api/rebar-certificates/snapshot')
  },

  async uploadFile(file: File, operator = '钢筋证书上传员'): Promise<WorkflowJson> {
    const contentBase64 = await fileToBase64(file)
    return readJson<WorkflowJson>('/api/rebar-certificates/imports', {
      method: 'POST',
      body: JSON.stringify({
        file_name: file.name,
        content_base64: contentBase64,
        operator,
      }),
    })
  },

  voidReport(reportId: string, reason: string, operator = '检测报告复核员'): Promise<WorkflowJson> {
    return readJson<WorkflowJson>(`/api/rebar-certificates/reports/${encodeURIComponent(reportId)}/void`, {
      method: 'POST',
      body: JSON.stringify({ reason, operator }),
    })
  },

  archiveCounterpart(
    reportId: string,
    payload: { counterpart_issue_no?: string; actual_received_at?: string; archived_by?: string },
  ): Promise<WorkflowJson> {
    return readJson<WorkflowJson>(
      `/api/rebar-certificates/reports/${encodeURIComponent(reportId)}/archive-counterpart`,
      {
        method: 'POST',
        body: JSON.stringify({ archived_by: '检测报告归档员', ...payload }),
      },
    )
  },
}
