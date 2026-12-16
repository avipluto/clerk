import { api } from './api'
import { Approvals } from './Approvals'
import { Inbox } from './Inbox'
import { Metrics } from './Metrics'
import { Patterns } from './Patterns'
import { usePoll, useReviewer, useRoute } from './util'

export default function App() {
  const [route, go] = useRoute()
  const [reviewer, setReviewer] = useReviewer()
  const pending = usePoll(() => api.approvals('pending'), 4000)
  const proposed = usePoll(async () => (await api.patterns()).filter((p) => p.status === 'proposed').length, 8000)
  const health = usePoll(api.health, 15000)
  const page = route[0] ?? 'tickets'
  const nav: [string, string, number | null | undefined][] = [
    ['tickets', 'Inbox', null],
    ['approvals', 'Approvals', pending.data?.length],
    ['patterns', 'Patterns', proposed.data],
    ['metrics', 'Metrics', null],
  ]
  const services = Object.entries(health.data ?? {}).filter(([k]) => k !== 'llm_mode' && k !== 'demo')
  const demo = health.data?.demo
  return (
    <>
      <header className="top">
        <div className="brand"><h1>Clerk</h1><span>the LLM translates, code decides</span></div>
        <nav className="nav">
          {nav.map(([to, label, n]) => (
            <a key={to} href={`#/${to}`} className={page === to ? 'on' : ''}>
              {label}{n ? <span className="count">{n}</span> : null}
            </a>
          ))}
        </nav>
        <div className="who">
          <span className="health" title={services.map(([k, v]) => `${k}: ${v}`).join('\n') || 'checking…'}>
            {services.map(([k, v]) => <span key={k} className={`dot ${v === 'ok' ? 'ok' : 'bad'}`} />)}
          </span>
          <label htmlFor="reviewer">Reviewer</label>
          <input id="reviewer" value={reviewer} placeholder="your name" onChange={(e) => setReviewer(e.target.value)} />
        </div>
      </header>
      {demo && (
        <div className="demo-bar">
          <b>Public demo.</b> A scripted stand-in model reads the tickets, so it's free and needs no key; locally Clerk
          uses qwen2.5 through an LLM gateway. The history was simulated at startup, and everything resets when the
          server restarts. <a href="https://github.com/avipluto/clerk">Source and results on GitHub</a>
          {demo !== 'ready' && <span className="warming"> · warming up: {demo}…</span>}
        </div>
      )}
      <main>
        {page === 'tickets' && <Inbox selected={route[1]} go={go} />}
        {page === 'approvals' && <Approvals onChange={pending.reload} />}
        {page === 'patterns' && <Patterns />}
        {page === 'metrics' && <Metrics />}
      </main>
    </>
  )
}
