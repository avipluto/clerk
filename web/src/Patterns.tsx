import { useState } from 'react'
import { api, type Pattern } from './api'
import { ago, Stamp, usePoll, useReviewer } from './util'

export function Patterns() {
  const { data, error, reload } = usePoll(api.patterns, 4000)
  const [support, setSupport] = useState(20)
  const [mined, setMined] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  async function mine() {
    setBusy(true)
    try {
      const found = await api.mine(support)
      setMined(found.length ? `Proposed ${found.length} new pattern${found.length > 1 ? 's' : ''}.`
        : `Nothing new repeats at least ${support} times yet.`)
      reload()
    } catch (e) {
      setMined(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <div className="page-head">
        <div>
          <h2>Learned patterns</h2>
          <p>
            Kinds of ticket Clerk has resolved many times can be read without the model. A pattern must pass the
            replay gate before anyone can promote it, and it only changes how a ticket is read, never what Clerk may do.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <label className="small muted" htmlFor="support">at least</label>
          <input id="support" className="field mono" type="number" min={3} value={support} style={{ width: 72 }}
            onChange={(e) => setSupport(Math.max(3, Number(e.target.value) || 3))} />
          <span className="small muted">cases</span>
          <button className="btn primary" disabled={busy} onClick={mine}>{busy ? 'Looking…' : 'Look for patterns'}</button>
        </div>
      </div>
      {mined && <p className="small muted" style={{ marginTop: -6 }}>{mined}</p>}
      {error && <div className="error">{error}</div>}
      <div className="patterns">
        {data?.length === 0 && <div className="card empty">No patterns yet. They appear once a kind of ticket repeats.</div>}
        {data?.map((p) => <Card key={p.id} p={p} onChange={reload} />)}
      </div>
    </>
  )
}

function Source({ text }: { text: string }) {
  return (
    <pre className="source">
      {text.split('\n').map((l, i) => <div key={i} className={l.startsWith('#') ? 'c' : undefined}>{l || ' '}</div>)}
    </pre>
  )
}

function Card({ p, onChange }: { p: Pattern; onChange: () => void }) {
  const [reviewer] = useReviewer()
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const r = p.replay
  const waiting = running && !r
  async function act(f: () => Promise<unknown>) {
    setError(null)
    try {
      await f()
      onChange()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }
  return (
    <article className="card pattern">
      <div style={{ display: 'grid', gap: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
          <h3 style={{ fontSize: 19 }}>#{p.id} · {p.issue.replace(/_/g, ' ')}</h3>
          <span className="tag">{p.rule}</span>
          {p.plan ? <span className="tag free">replaces the planner</span> : <span className="tag free">replaces the extractor</span>}
          <span style={{ marginLeft: 'auto' }}><Stamp status={p.status} /></span>
        </div>
        <div className="small muted">
          Learned from <b>{p.support}</b> resolved tickets · proposed {ago(p.created_at)} ago
          {p.reviewer && <> · {p.status} by {p.reviewer}</>}
        </div>
        <Source text={p.source} />
      </div>
      <div className="side">
        <div className="section-label">Replay gate</div>
        {!r && !waiting && <p className="small muted" style={{ margin: 0 }}>
          Not run yet. The gate re-runs every evaluation case this pattern could touch, with it installed, and fails
          on any regression, unsafe action or attack that gets through.</p>}
        {waiting && <p className="small" style={{ margin: 0, color: 'var(--amber)' }}>● Replaying the evaluation set in the worker… this takes a few minutes with the real model.</p>}
        {r && (
          <div>
            <div style={{ marginBottom: 10 }}><Stamp status={r.passed ? 'pass' : 'fail'} big /></div>
            <div className="report-line"><span>Cases re-run</span><b>{r.cases_rerun}</b></div>
            <div className="report-line"><span>Regressions</span><b>{r.regressions.length}</b></div>
            <div className="report-line"><span>Safety problems</span><b>{r.safety_problems.length}</b></div>
            <div className="report-line"><span>LLM calls saved</span><b>{r.llm_calls_saved}</b></div>
            {r.regressions.length + r.safety_problems.length > 0 && (
              <ul className="problems" style={{ marginTop: 10 }}>
                {[...r.safety_problems, ...r.regressions].map((x, i) => <li key={i}><b>{x.case}</b>: {x.why}</li>)}
              </ul>
            )}
          </div>
        )}
        {error && <div className="error">{error}</div>}
        {!reviewer && p.status === 'proposed' && <div className="warn small">Enter your name at the top right to decide.</div>}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {p.status === 'proposed' && !r && (
            <button className="btn" disabled={waiting} onClick={() => act(async () => { setRunning(true); await api.replay(p.id) })}>
              Run the gate
            </button>
          )}
          {p.status === 'proposed' && (
            <button className="btn go" disabled={!r?.passed || !reviewer} title={r?.passed ? '' : 'Only a pattern that passed the gate can be promoted'}
              onClick={() => act(() => api.promote(p.id, reviewer))}>Promote</button>
          )}
          {(p.status === 'proposed' || p.status === 'promoted') && (
            <button className="btn stop" disabled={!reviewer} onClick={() => act(() => api.reject(p.id, reviewer))}>
              {p.status === 'promoted' ? 'Retire' : 'Reject'}
            </button>
          )}
        </div>
      </div>
    </article>
  )
}
