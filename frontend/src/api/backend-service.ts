import { fetchJson, request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }
export type { EntryRow, ActionResult, OverviewResult, PageResult }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

export type EndpointPosition = {
  端点: string
  测点编号: string
  '坐标X(m)': string
  '坐标Y(m)': string
  回执编号: string
}

export type DeliveryReceipt = {
  回执编号: string
  可沿用上次定位: boolean
  是否需等端点核齐: boolean
  说明: string
  可沿用的端点?: string
  需重新交付的端点?: string[]
  初步定位: EndpointPosition[]
  退回端点: { 端点: string; 引用值: string; 测点编号: string; 错误: string }[]
}

export type ProfileDelivery = {
  剖面ID: number
  剖面编号: string
  回执: DeliveryReceipt[]
}

export async function loadProfileDelivery(id: number): Promise<ProfileDelivery> {
  return await fetchJson<ProfileDelivery>(`/api/profile_section/${id}/delivery`)
}

/** 供剖面工作台读取最近一次编绘回执，单独拉交付表以免列表接口变重。 */
export async function loadProfileReceipt(
  id: number,
): Promise<DeliveryReceipt | null> {
  const payload = await loadProfileDelivery(id)
  return payload.回执.length ? payload.回执[payload.回执.length - 1] : null
}

export async function downloadDelivery(id: number): Promise<void> {
  const response = await request(`/api/profile_section/${id}/delivery/export`)
  if (!response.ok) throw new Error('端点坐标交付表导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `profile_section-${id}-delivery.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}
