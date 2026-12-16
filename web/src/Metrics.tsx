import { useState } from 'react'
import { api, type Status, type Summary } from './api'
import { pct, usePoll } from './util'

const STATUS: { key: Status; label: string; color: string }[] = [
  { key: 'resolved', label: 'Resolved', color: 'var(--green)' },
  { key: 'needs_info', label: 'Asked customer', color: 'var(--blue)' },
  { key: 'awaiting_approval', label: 'Awaiting approval', color: 'var(--amber)' },
  { key: 'escalated', label: 'Escalated', color: 'var(--red)' },
  { key: 'failed', label: 'Failed', color: '#6e1a13' },
  { key: 'running', label: 'Running', color: 'var(--ink-3)' },
  { key: 'queued', label: 'Queued', color: '#c4bcab' },
]

export function Metrics() {
  const { data: m, error } = usePoll(api.metrics, 5000)
  if (error) return <div className="error">{error}</div>
  if (!m) return <p className="muted">Loading…</p>
  return (
    <>
      <div className="page-head">
        <div>
          <h2>Metrics</h2>
          <p>
            The headline is the share of resolved tickets that needed no LLM call. It should rise as Clerk learns,
            while accuracy and safety stay where they are.
          </p>
        </div>
      </div>
      <div className="tiles">
        <div className="card tile hero">
          <div className="label">Resolved with no LLM call</div>
          <div className="value">{pct(m.no_llm_share)}</div>
          <div className="sub">{m.resolved_without_llm} of {m.resolved} resolved · {m.read_by_fast_path} read by a learned pattern</div>
        </div>
        <Tile label="Tickets" value={m.tickets} />
        <Tile label="LLM calls per ticket" value={m.llm_calls_per_ticket.toFixed(2)} />
        <Tile label="Tokens per ticket" value={m.tokens_per_ticket} />
        <Tile label="Escalated to a person" value={pct(m.escalation_rate)} />
        <Tile label="Waiting for approval" value={m.pending_approvals} />
        <Tile label="Changes made" value={m.actions.done ?? 0} sub={m.actions.undone ? `${m.actions.undone} undone` : undefined} />
        <Tile label="Promoted patterns" value={m.promoted_patterns} />
      </div>

      <section className="card chart" style={{ marginBottom: 18 }}>
        <div className="chart-head"><h3>Where tickets ended up</h3><span className="small muted">{m.tickets} tickets</span></div>
        <div className="statusbar" role="img" aria-label="Tickets by status">
          {STATUS.filter((s) => m.by_status[s.key]).map((s) => (
            <div key={s.key} title={`${s.label}: ${m.by_status[s.key]}`}
              style={{ flexGrow: m.by_status[s.key], background: s.color }} />
          ))}
        </div>
        <div className="legend">
          {STATUS.filter((s) => m.by_status[s.key]).map((s) => (
            <span key={s.key}><i style={{ background: s.color }} />{s.label} <b className="mono">{m.by_status[s.key]}</b></span>
          ))}
        </div>
      </section>

      <div className="charts">
        <DayChart title="Resolved with no LLM call" days={m.by_day} value={(d) => d.no_llm_share} max={1}
          fmt={(v) => pct(v)} detail={(d) => `${d.resolved_without_llm} of ${d.resolved} resolved`} />
        <DayChart title="LLM calls per ticket" days={m.by_day} value={(d) => d.llm_calls_per_ticket}
          max={Math.max(2, ...m.by_day.map((d) => d.llm_calls_per_ticket))}
          fmt={(v) => v.toFixed(2)} detail={(d) => `${d.tickets} tickets`} />
      </div>
    </>
  )
}

function Tile({ label, value, sub }: { label: string; value: string | number; sub?: string }) {
  return (
    <div className="card tile">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {sub && <div className="small muted">{sub}</div>}
    </div>
  )
}

type Day = Summary & { day: string }

/** One measure by day, as columns: one series, so no legend; hover for the value, or switch to the table. */
function DayChart({ title, days, value, max, fmt, detail }: {
  title: string; days: Day[]; value: (d: Day) => number; max: number; fmt: (v: number) => string; detail: (d: Day) => string
}) {
  const [hover, setHover] = useState<number | null>(null)
  const [table, setTable] = useState(false)
  const W = 560, H = 220, L = 44, B = 26, T = 10
  const shown = days.slice(-14)
  const slot = (W - L) / Math.max(shown.length, 1)
  const bw = Math.min(36, slot * 0.6)
  const y = (v: number) => T + (H - T - B) * (1 - v / max)
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * max)
  return (
    <section className="card chart">
      <div className="chart-head">
        <h3>{title}</h3>
        <button className="btn small" onClick={() => setTable(!table)}>{table ? 'Chart' : 'Table'}</button>
      </div>
      {shown.length === 0 && <p className="muted">No tickets yet.</p>}
      {shown.length > 0 && table && (
        <table className="table">
          <thead><tr><th>Day</th><th className="n">{title}</th><th className="n">Of</th></tr></thead>
          <tbody>{shown.map((d) => <tr key={d.day}><td>{d.day}</td><td className="n">{fmt(value(d))}</td><td className="n">{detail(d)}</td></tr>)}</tbody>
        </table>
      )}
      {shown.length > 0 && !table && (
        <div style={{ position: 'relative' }}>
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${title} by day`}>
            {ticks.map((t) => (
              <g key={t}>
                <line className="grid" x1={L} x2={W} y1={y(t)} y2={y(t)} />
                <text className="axis" x={L - 8} y={y(t) + 4} textAnchor="end">{fmt(t)}</text>
              </g>
            ))}
            {shown.map((d, i) => {
              const v = value(d)
              const x = L + slot * i + (slot - bw) / 2
              const top = y(v)
              const h = Math.max(0, H - B - top)
              const r = Math.min(4, h)
              return (
                <g key={d.day}>
                  {h > 0 && (
                    <path className={`bar${hover !== null && hover !== i ? ' dim' : ''}`}
                      d={`M${x},${H - B} V${top + r} Q${x},${top} ${x + r},${top} H${x + bw - r} Q${x + bw},${top} ${x + bw},${top + r} V${H - B} Z`} />
                  )}
                  {(shown.length <= 8 || i % Math.ceil(shown.length / 8) === 0) && (
                    <text className="axis" x={x + bw / 2} y={H - 8} textAnchor="middle">{d.day.slice(5)}</text>
                  )}
                  <rect className="hit" x={L + slot * i} y={T} width={slot} height={H - T - B}
                    onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} />
                </g>
              )
            })}
          </svg>
          {hover !== null && (
            <div className="tip" style={{
              left: `${((L + slot * hover + slot / 2) / W) * 100}%`,
              top: `${(y(value(shown[hover])) / H) * 100}%`,
            }}>
              {shown[hover].day} · <b>{fmt(value(shown[hover]))}</b> · {detail(shown[hover])}
            </div>
          )}
        </div>
      )}
    </section>
  )
}
