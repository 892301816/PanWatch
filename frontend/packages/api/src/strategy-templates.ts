import { fetchAPI } from './client'

/** 内置策略模板：可查看真实参数，并 fork 成可编辑草稿。 */

export interface TemplateParam {
  id: string
  label: string
  type: string
  default?: number | boolean | string
  min?: number
  max?: number
  step?: number
}

export interface StrategyTemplate {
  id: string
  name: string
  description: string
  tags: string[]
  module: string
  params: TemplateParam[]
  scoring: Record<string, number>
  stop_loss: number | null
  max_hold_days: number | null
}

export interface StrategyTemplateList {
  items: StrategyTemplate[]
  total: number
  factor_version: string
}

export function fetchStrategyTemplates(): Promise<StrategyTemplateList> {
  return fetchAPI<StrategyTemplateList>('/strategy/templates')
}

export function forkStrategyTemplate(
  templateId: string,
  payload: {
    scope?: 'global' | 'stock'
    symbol?: string
    name?: string
    market?: string
    params?: Record<string, number | boolean | string>
  } = {},
): Promise<{ ok: boolean; template_id: string; draft: Record<string, unknown> }> {
  return fetchAPI(`/strategy/templates/${encodeURIComponent(templateId)}/fork`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}
