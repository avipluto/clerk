import { useState } from 'react'
import { api, type Approval } from './api'
import { ago, Diff, ruleTag, Stamp, TOOL_WORDS, usePoll, useReviewer } from './util'

export function Approvals({ onChange }: { onChange: () => void }) {
  const pending = usePoll(() => api.approvals('pending'), 3000)
  const approved = usePoll(() => api.approvals('approved'), 6000)
  const rejected = usePoll(() => api.approvals('rejected'), 6000)
  const decided = [...(approved.data ?? []), ...(rejected.data ?? [])]
    .sort((a, b) => (b.decided_at ?? '').localeCompare(a.decided_at ?? '')).slice(0, 10)
  const refresh = () => { pending.reload(); approved.reload(); rejected.reload(); onChange() }
  return (
    <>
      <div className="page-head">
        <div>
          <h2>Approvals</h2>
          <p>
            Plans that need a person: refunds, and anything the LLM planner proposed. You see the exact change it
            would make, and where every value came from. Nothing runs until you decide.
          </p>
        </div>
      </div>
      {pending.error && <div className="error">{pending.error}</div>}
      <div className="queue">
        {pending.data?.length === 0 && <div className="card empty">Nothing is waiting. Plans that need approval will appear here.</div>}
        {pending.data?.map((a) => <Card key={a.id} a={a} onDone={refresh} />)}
      </div>
      {decided.length > 0 && (
        <>
          <h3 style={{ margin: '32px 0 10px', fontSize: 18 }}>Recently decided</h3>
          <div className="card decided">
            {decided.map((a) => (
              <div key={a.id} className="decided-row">
                <Stamp status={a.status} />
                <span>
                  <a href={`#/tickets/${a.ticket_id}`}>{a.ticket?.text.slice(0, 90)}</a>
                  {a.note && <span className="muted"> · “{a.note}”</span>}
                </span>
                <span className="small muted">{a.reviewer} · {a.decided_at && ago(a.decided_at)} ago</span>
              </div>
            ))}
          </div>
        </>
      )}
    </>
  )
}

function Card({ a, onDone }: { a: Approval; onDone: () => void }) {
  const [reviewer] = useReviewer()
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  async function decide(d: 'approve' | 'reject') {
    setBusy(true)
    setError(null)
    try {
      await api.decide(a.id, d, reviewer, note)
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }
  return (
    <article className="card approval">
      <div style={{ display: 'grid', gap: 18 }}>
        <div>
          <div className="section-label">
            {a.ticket?.customer} wrote · {ago(a.created_at)} ago · <a href={`#/tickets/${a.ticket_id}`}>open ticket</a>
          </div>
          <p className="letter">{a.ticket?.text}</p>
        </div>
        <div>
          <div className="section-label">The plan {ruleTag(a.plan.rule)}</div>
          <div className="steps">
            {a.plan.steps.map((s, i) => (
              <div key={i}>
                <div className="step-title">{i + 1}. {TOOL_WORDS[s.tool] ?? s.tool} <code className="muted">{s.tool}</code></div>
                <Diff lines={a.diff[String(i)] ?? []} />
              </div>
            ))}
          </div>
        </div>
        <div>
          <div className="section-label">Where each value came from</div>
          <table className="evidence">
            <thead><tr><th>Fact</th><th>Value</th><th>Evidence</th></tr></thead>
            <tbody>
              {a.evidence.map((e) => (
                <tr key={e.fact}>
                  <td><code>{e.fact}</code></td>
                  <td><code>{String(e.value)}</code></td>
                  <td>
                    <span className={`tag ${/word for word|quote/i.test(e.evidence) ? 'untrusted' : 'trusted'}`}>
                      {/word for word|quote/i.test(e.evidence) ? 'customer quote' : 'database'}
                    </span>{' '}{e.evidence}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className="side">
        <div className="section-label">Your decision</div>
        {a.warnings.map((w) => <div key={w} className="warn">⚠ {w}</div>)}
        <textarea placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} aria-label="Note" />
        {!reviewer && <div className="warn small">Enter your name at the top right: every decision is recorded under it.</div>}
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn go" disabled={busy || !reviewer} onClick={() => decide('approve')}>Approve and run</button>
          <button className="btn stop" disabled={busy || !reviewer} onClick={() => decide('reject')}>Reject</button>
        </div>
        {error && <div className="error">{error}</div>}
        <p className="small muted" style={{ margin: 0 }}>
          If the data changes between now and running, the change is refused rather than applied to stale values.
        </p>
      </div>
    </article>
  )
}
