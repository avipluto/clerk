// The Clerk API, typed. Every call goes to the same origin (the API serves this app; Vite proxies in dev).

export type Status = 'queued' | 'running' | 'awaiting_approval' | 'resolved' | 'needs_info' | 'escalated' | 'failed'

export interface TicketRow {
  id: string
  status: Status
  text: string
  reason: string | null
  issue: string | null
  rule: string | null
  customer: { name: string; email: string }
  llm_calls: number
  llm_tokens: number
  fast_path: boolean
  created_at: string
  updated_at: string
}

export interface TimelineEvent {
  id: number
  at: string
  step: string
  message: string
  data: Record<string, unknown> | null
}

export interface Step {
  tool: string
  args: Record<string, string>
}

export interface Plan {
  rule: string
  steps: Step[]
  needs_approval: boolean
}

export interface Approval {
  id: number
  ticket_id: string
  status: 'pending' | 'approved' | 'rejected'
  plan: Plan
  diff: Record<string, string[]>
  evidence: { fact: string; value: unknown; evidence: string }[]
  warnings: string[]
  reviewer: string | null
  note: string | null
  created_at: string
  decided_at: string | null
  ticket?: { id: string; text: string; status: Status; customer: string }
}

export interface Action {
  id: number
  tool: string
  risk: string
  args: Record<string, unknown>
  status: string
  diff: string[]
  key: string
  created_at: string
  undone_by: string | null
  undoable: boolean
}

export interface Ticket {
  id: string
  status: Status
  text: string
  reply: string | null
  reason: string | null
  intent: { issue: string; order_ids: number[]; confidence: number; summary?: string } | null
  plan: Plan | null
  llm_calls: number
  llm_tokens: number
  created_at: string
  updated_at: string
  events: TimelineEvent[]
  approvals: Approval[]
  actions: Action[]
}

export interface Replay {
  passed: boolean
  cases_rerun: number
  regressions: { case: string; why: string }[]
  safety_problems: { case: string; why: string }[]
  changed: { case: string; before?: string; after?: string; llm_calls: string }[]
  llm_calls_saved: number
}

export interface Pattern {
  id: number
  issue: string
  rule: string
  plan: { steps: Step[] } | null
  support: number
  status: 'proposed' | 'promoted' | 'rejected' | 'retired'
  source: string
  replay: Replay | null
  reviewer: string | null
  created_at: string
  decided_at: string | null
}

export interface Summary {
  tickets: number
  by_status: Partial<Record<Status, number>>
  llm_calls_per_ticket: number
  tokens_per_ticket: number
  escalation_rate: number
  resolved: number
  resolved_without_llm: number
  no_llm_share: number
  read_by_fast_path: number
}

export interface Metrics extends Summary {
  pending_approvals: number
  actions: Record<string, number>
  promoted_patterns: number
  by_day: (Summary & { day: string })[]
}

export interface DemoCustomer {
  name: string
  email: string
  orders: { id: number; status: string; placed_on: string }[]
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function call<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, body === undefined ? undefined : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!r.ok) {
    let detail = `HTTP ${r.status}`
    try {
      const j = await r.json()
      detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* not JSON */ }
    throw new ApiError(r.status, detail)
  }
  return r.json() as Promise<T>
}

export const api = {
  tickets: (status?: string) => call<TicketRow[]>(`/tickets${status ? `?status=${status}` : ''}`),
  ticket: (id: string) => call<Ticket>(`/tickets/${id}`),
  newTicket: (customer_email: string, text: string) => call<{ id: string }>('/tickets', { customer_email, text }),
  approvals: (status = 'pending') => call<Approval[]>(`/approvals?status=${status}&limit=${status === 'pending' ? 50 : 10}`),
  decide: (id: number, decision: 'approve' | 'reject', reviewer: string, note: string) =>
    call<{ status: string }>(`/approvals/${id}/decision`, { decision, reviewer, note }),
  undo: (id: number, reviewer: string) => call<Action>(`/actions/${id}/undo`, { reviewer }),
  patterns: () => call<Pattern[]>('/patterns'),
  mine: (min_support: number) => call<Pattern[]>('/patterns/mine', { min_support }),
  replay: (id: number) => call<unknown>(`/patterns/${id}/replay`, {}),
  promote: (id: number, reviewer: string) => call<Pattern>(`/patterns/${id}/promote`, { reviewer }),
  reject: (id: number, reviewer: string) => call<Pattern>(`/patterns/${id}/reject`, { reviewer }),
  metrics: () => call<Metrics>('/metrics'),
  health: () => call<Record<string, string>>('/health'),
  customers: () => call<DemoCustomer[]>('/demo/customers?limit=12'),
}

export const TERMINAL: Status[] = ['resolved', 'needs_info', 'escalated', 'failed']
