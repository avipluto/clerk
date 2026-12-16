import { useCallback, useEffect, useRef, useState } from 'react'

/** Fetch now and every `ms` while the tab is visible. `reload` fetches at once. */
export function usePoll<T>(load: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const loadRef = useRef(load)
  loadRef.current = load
  const reload = useCallback(async () => {
    try {
      setData(await loadRef.current())
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [])
  useEffect(() => {
    reload()
    const t = setInterval(() => { if (!document.hidden) reload() }, ms)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ms, reload, ...deps])
  return { data, error, reload }
}

/** The route lives in the URL hash: #/approvals, #/tickets/<id>. */
export function useRoute(): [string[], (to: string) => void] {
  const read = () => window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  const [parts, setParts] = useState(read)
  useEffect(() => {
    const on = () => setParts(read())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return [parts, (to: string) => { window.location.hash = to }]
}

/** The reviewer's name, remembered on this machine. Every decision is recorded under it. */
export function useReviewer(): [string, (v: string) => void] {
  const [name, setName] = useState(() => localStorage.getItem('clerk.reviewer') ?? '')
  return [name, (v: string) => { setName(v); localStorage.setItem('clerk.reviewer', v) }]
}

export function ago(iso: string): string {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return `${Math.floor(s)}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

const WORDS: Record<string, string> = {
  awaiting_approval: 'awaiting approval',
  needs_info: 'asked customer',
  pass: 'gate passed',
  fail: 'gate failed',
}

export function Stamp({ status, big }: { status: string; big?: boolean }) {
  return <span className={`stamp s-${status}${big ? ' big' : ''}`}>{WORDS[status] ?? status.replace(/_/g, ' ')}</span>
}

export function pct(x: number, digits = 0): string {
  return `${(x * 100).toFixed(digits)}%`
}

/** "orders.10030.ship_to: 62 Harbour Road → 8 Station Lane" → target, before, after */
export function splitDiff(line: string): { target: string; before: string | null; after: string } {
  const i = line.indexOf(': ')
  const target = line.slice(0, i)
  const rest = line.slice(i + 2)
  const j = rest.indexOf(' → ')
  return j < 0 ? { target, before: null, after: rest } : { target, before: rest.slice(0, j), after: rest.slice(j + 3) }
}

export function Diff({ lines }: { lines: string[] }) {
  return (
    <ul className="diff">
      {lines.map((l, i) => {
        const d = splitDiff(l)
        return (
          <li key={i}>
            <div className="target">{d.target}</div>
            {d.before !== null && <div className="minus">{d.before}</div>}
            <div className="plus">{d.after}</div>
          </li>
        )
      })}
    </ul>
  )
}

export const TOOL_WORDS: Record<string, string> = {
  get_order_status: 'Look up order status',
  cancel_order: 'Cancel the order',
  refund_payment: 'Refund a payment',
  change_address: 'Change the delivery address',
}

export function ruleTag(rule: string | null | undefined) {
  if (!rule) return null
  if (rule === 'llm_planner') return <span className="tag model">LLM planner</span>
  if (rule.startsWith('learned.')) return <span className="tag free">learned rule</span>
  return <span className="tag">{rule}</span>
}
