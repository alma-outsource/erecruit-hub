// The pages that are not file-driven tools: Home (tool cards + connection health), Job history,
// a single job (thin wrapper around JobView), Quick search, and Settings (tokens and connections).
import {
  ArrowRightIcon, ArrowsRightLeftIcon, BriefcaseIcon, BuildingOffice2Icon, CheckCircleIcon, DocumentDuplicateIcon,
  KeyIcon, LinkIcon, MagnifyingGlassIcon, MapPinIcon, PencilSquareIcon, QueueListIcon, UserPlusIcon,
  XCircleIcon,
} from '@heroicons/react/24/outline'
import type { ComponentType, SVGProps } from 'react'
import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Job, type SearchHit, type Status } from '../api'
import { JobView } from '../components/JobView'
import { Alert, Badge, Card, DataTable, Empty, Field, fmtSecs, fmtTime, ModePill, PageHead } from '../components/ui'
import { useMode } from '../mode'

type Icon = ComponentType<SVGProps<SVGSVGElement>>

/**
 * Route, icon and colour family per tool. Look up = blue, Load = green, Update = amber.
 * Keyed by backend tool name; a tool the backend lists but that is missing here gets no card.
 */
const TOOLS: Record<string, { to: string; icon: Icon; tint: string; group: string }> = {
  'dupe-check': { to: '/dupe-check', icon: DocumentDuplicateIcon, tint: 'bg-brand-50 text-brand-600', group: 'Look up' },
  'validate-addresses': { to: '/addresses', icon: MapPinIcon, tint: 'bg-brand-50 text-brand-600', group: 'Look up' },
  'load-companies': { to: '/load/companies', icon: BuildingOffice2Icon, tint: 'bg-leaf-50 text-leaf-700', group: 'Load' },
  'load-contacts': { to: '/load/contacts', icon: UserPlusIcon, tint: 'bg-leaf-50 text-leaf-700', group: 'Load' },
  'load-positions': { to: '/load/positions', icon: BriefcaseIcon, tint: 'bg-leaf-50 text-leaf-700', group: 'Load' },
  'update-owners': { to: '/update/owners', icon: ArrowsRightLeftIcon, tint: 'bg-amber-50 text-amber-600', group: 'Update' },
  'update-contact-fields': { to: '/update/contacts', icon: PencilSquareIcon, tint: 'bg-amber-50 text-amber-600', group: 'Update' },
}

// The recommended safe workflow, shown as steps on the home page.
const FLOW = ['Duplicate check', 'Dry run', 'Live run of 1 record', 'Check it in Erecruit', 'Live run of the rest']

/** Landing page: workflow steps, connection health, a card per tool and the latest jobs. */
export function HomePage() {
  const { meta, environment, entity } = useMode()
  const [jobs, setJobs] = useState<Job[]>([])
  const [status, setStatus] = useState<Status | null>(null)
  useEffect(() => {
    api.jobs().then(j => setJobs(j.slice(0, 8))).catch(() => {})
    api.status().then(setStatus).catch(() => {})
  }, [])
  const c = status?.credentials
  return (
    <div className="space-y-8">
      <section className="rounded-2xl bg-white p-8 ring-1 ring-slate-200">
        <div>
          <h1 className="text-3xl font-bold md:text-4xl">Erecruit Hub</h1>
          <p className="mt-2 max-w-2xl text-lg text-slate-600">Pick a tool, drop a spreadsheet, preview with a dry run, then run it live.</p>
          <ol className="mt-6 flex flex-wrap items-center gap-2">
            {FLOW.map((s, i) => (
              <li key={s} className="flex items-center gap-2">
                <span className="inline-flex items-center gap-2 rounded-full bg-slate-100 px-3 py-1.5 font-display text-sm font-bold text-navy-900">
                  <span className="grid size-5 place-items-center rounded-full bg-navy-900 text-[11px] text-white">{i + 1}</span>{s}
                </span>
                {i < FLOW.length - 1 && <ArrowRightIcon className="size-4 text-slate-300" />}
              </li>))}
          </ol>
          {c && (
            <div className="mt-6 flex flex-wrap items-center gap-2">
              <Health ok={!!c['quicksearch']} label="QuickSearch login" />
              {/* green if any production entity has a token (test-environment tokens are not counted) */}
              <Health ok={!!status!.tokens[`${environment}:${entity}`]?.source} label={`WebAPI token (${entity} / ${environment})`} />
              <Health ok={!!c['google']} label="Google address key" />
              <Link to="/settings" className="ml-1 font-display text-sm font-bold">Settings →</Link>
            </div>
          )}
        </div>
      </section>

      <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
        {/* Quick search is not a backend job tool (not in meta.tools), so its card is added by hand */}
        <ToolCard to="/search" icon={MagnifyingGlassIcon} tint="bg-brand-50 text-brand-600" group="Look up" title="Quick search" writes={false}
          desc="Look up a company, contact or candidate by name, email or phone across all entities."
          replaces="the probe_quicksearch_*.py scripts" />
        {meta?.tools.map(t => {
          const v = TOOLS[t.name]
          return v && <ToolCard key={t.name} {...v} title={t.title} writes={t.writes} desc={t.description} replaces={t.replaces} />
        })}
      </div>

      <Card title={<><QueueListIcon className="size-5 text-violet-600" />Recent jobs</>}
        actions={<Link to="/jobs" className="font-display text-sm font-bold">All jobs →</Link>}>
        <JobList jobs={jobs} />
      </Card>
    </div>
  )
}

/** Clickable home-page card for one tool, with a "writes" / "read-only" tag. */
function ToolCard({ to, icon: I, tint, group, title, writes, desc, replaces }: {
  to: string; icon: Icon; tint: string; group: string; title: string; writes: boolean; desc: string; replaces: string
}) {
  return (
    <Link to={to} className="group relative flex flex-col overflow-hidden rounded-2xl bg-white p-6 text-slate-700 shadow-sm ring-1 ring-slate-200/80 transition hover:shadow-md hover:ring-brand-300">
      <div className="flex items-start justify-between">
        <span className={`grid size-11 place-items-center rounded-xl ${tint}`}><I className="size-6" /></span>
        <span className={`rounded-full px-2.5 py-0.5 font-display text-[11px] font-bold ${writes ? 'bg-orange-100 text-orange-700' : 'bg-sky-100 text-sky-700'}`}>
          {writes ? 'writes' : 'read-only'}
        </span>
      </div>
      <div className="mt-4 font-display text-[11px] font-bold uppercase tracking-wider text-slate-400">{group}</div>
      <div className="font-display text-lg font-bold text-slate-900 group-hover:text-brand-700">{title}</div>
      <p className="mt-1.5 flex-1 text-[15px] text-slate-600">{desc}</p>
      <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-400">
        <span className="truncate">Replaces: {replaces}</span>
        <ArrowRightIcon className="size-4 shrink-0 text-brand-500 transition group-hover:translate-x-1" />
      </div>
    </Link>
  )
}

/** Connection status chip: green tick when set up, grey cross when not. */
function Health({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 font-display text-xs font-bold ring-1 ${
      ok ? 'bg-leaf-50 text-leaf-800 ring-leaf-200' : 'bg-slate-50 text-slate-500 ring-slate-200'}`}>
      {ok ? <CheckCircleIcon className="size-4 text-leaf-600" /> : <XCircleIcon className="size-4 text-slate-400" />}{label}
    </span>
  )
}

// Shared header-cell style for the simple tables on this page.
const TH = 'px-4 py-2.5 text-left font-display text-xs font-bold uppercase tracking-wider text-slate-400'

/** Table of jobs; each row opens that job. Live runs get a red LIVE tag. */
function JobList({ jobs }: { jobs: Job[] }) {
  const navigate = useNavigate()
  if (!jobs.length) return <Empty>No jobs yet.</Empty>
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full text-[15px]">
        <thead className="border-b border-slate-100"><tr>
          {['Job', 'Status', 'Run by', 'Target', 'Rows', 'Started', 'Time'].map(h => <th key={h} className={TH}>{h}</th>)}
        </tr></thead>
        <tbody className="divide-y divide-slate-100">{jobs.map(j => (
          <tr key={j.id} className="cursor-pointer transition hover:bg-brand-50/60" onClick={() => navigate(`/jobs/${j.id}`)}>
            <td className="px-4 py-3 font-display font-bold text-slate-800">{j.title}</td>
            <td className="px-4 py-3"><Badge value={j.status} /></td>
            <td className="px-4 py-3 text-slate-600" title={[j.run_by_email, j.cancelled_by && `Cancelled by ${j.cancelled_by}`].filter(Boolean).join(' - ') || undefined}>{j.run_by || 'unknown'}</td>
            <td className="px-4 py-3 capitalize text-slate-600">{String(j.params.entity ?? '')} / {String(j.params.environment ?? '')}
              {j.params.dry_run === false && <span className="ml-2 rounded bg-rose-100 px-1.5 font-display text-[11px] font-bold text-rose-700">LIVE</span>}</td>
            <td className="px-4 py-3 font-display font-bold text-slate-700">{j.row_count}</td>
            <td className="px-4 py-3 text-slate-500">{fmtTime(j.created)}</td>
            <td className="px-4 py-3 text-slate-500">{fmtSecs(j.elapsed)}</td>
          </tr>))}
        </tbody>
      </table>
    </div>
  )
}

/** All jobs (web and CLI). */
export function JobsPage() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [who, setWho] = useState('')
  const people = [...new Set(jobs.map(j => j.run_by || 'unknown'))].sort()
  const shown = who ? jobs.filter(j => (j.run_by || 'unknown') === who) : jobs
  // Refresh every 3 s so running jobs' status and newly started jobs (e.g. from the CLI) appear by themselves.
  useEffect(() => {
    const load = () => api.jobs().then(setJobs).catch(() => {})
    load()
    const t = setInterval(load, 3000)
    return () => clearInterval(t)
  }, [])
  return (
    <div className="space-y-6">
      <PageHead title="Job history">Every run - from the web app or the command line - with who ran it, its log, results and files. Kept in <code>var/jobs</code>.</PageHead>
      <Card actions={<>
        <select className="w-auto" value={who} onChange={e => setWho(e.target.value)} aria-label="Filter by person">
          <option value="">Everyone</option>
          {people.map(p => <option key={p} value={p}>{p}</option>)}
        </select>
        <a className="btn" href={api.jobLogUrl} download>Download log</a>
      </>}><JobList jobs={shown} /></Card>
    </div>
  )
}

/** /jobs/:id - reads the id from the URL and hands it to JobView. */
export function JobPage() {
  const { id = '' } = useParams()
  return <JobView jobId={id} />
}

// Search covers all three entities by default (Skyhawk can be searched but not loaded into).
const ENTS = ['outsource', 'crewforce', 'skyhawk']

/** Read-only live lookup across entities. Uses the global Environment, ignores Entity and Dry run. */
export function SearchPage() {
  const { environment } = useMode()
  const [q, setQ] = useState('')
  const [ents, setEnts] = useState(ENTS)
  const [hits, setHits] = useState<SearchHit[] | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const run = async (e?: React.FormEvent) => {
    e?.preventDefault()
    if (q.trim().length < 2) return  // one character would match far too much
    setBusy(true); setErr('')
    try { setHits((await api.search(q.trim(), ents, environment)).results) } catch (x) { setErr(String((x as Error).message)) }
    finally { setBusy(false) }
  }
  const cols = ['type', 'entity', 'id', 'name', 'detail', 'status', 'owner', 'phone', 'email']
  return (
    <div className="space-y-6">
      <PageHead title="Quick search" pill={<ModePill mode="ro" />}>
        Search Erecruit live by company or person name, email, or phone (any format). Same engine as the duplicate precheck.
      </PageHead>
      <div>
        <form className="flex items-center gap-2 rounded-2xl bg-white p-2 shadow-sm ring-1 ring-slate-200 focus-within:ring-2 focus-within:ring-brand-500" onSubmit={run}>
          <MagnifyingGlassIcon className="ml-3 size-6 shrink-0 text-brand-500" />
          <input autoFocus className="bg-transparent text-lg shadow-none ring-0 focus:ring-0" value={q} onChange={e => setQ(e.target.value)}
            placeholder="e.g. Facility Solutions Group, jdoe@acme.com, (212) 555-0100" />
          <button className="btn-primary shrink-0 px-6 py-3" disabled={busy}>{busy ? 'Searching...' : 'Search'}</button>
        </form>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-display text-xs font-bold uppercase tracking-wider text-slate-400">Entities</span>
        {ENTS.map(e => {
          const on = ents.includes(e)
          return (
            <button key={e} type="button" onClick={() => setEnts(s => on ? s.filter(v => v !== e) : [...s, e])}
              className={`rounded-full px-3.5 py-1.5 font-display text-sm font-bold capitalize ring-1 transition ${
                on ? 'bg-navy-900 text-white ring-navy-900' : 'bg-white text-slate-500 ring-slate-200 hover:ring-brand-300'}`}>
              {e}
            </button>)
        })}
      </div>
      {err && <Alert tone="bad">{err}</Alert>}
      {hits && <Card title={`${hits.length} result(s)`}><DataTable columns={cols} rows={hits as unknown as Record<string, unknown>[]} verdictKeys={[]} /></Card>}
    </div>
  )
}

/**
 * Connection status and pasting a WebAPI token. Secrets are never shown: the backend only says
 * whether each one is set. The token form has its own environment/entity pickers, independent of
 * the global toggles, so any of the four tokens can be set from here.
 */
export function SettingsPage() {
  const [status, setStatus] = useState<Status | null>(null)
  const [env, setEnv] = useState<'production' | 'test'>('production')
  const [ent, setEnt] = useState<'outsource' | 'crewforce'>('outsource')
  const [token, setToken] = useState('')
  const [msg, setMsg] = useState('')
  const load = () => api.status().then(setStatus).catch(e => setMsg(String(e)))
  // Refresh every 15 s: tokens expire after about 10 minutes, so the "Expires" column must stay current.
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t) }, [])
  const save = async () => {
    try { await api.setToken(env, ent, token); setToken(''); setMsg('Token saved in memory for this session.'); load() }
    catch (e) { setMsg(String((e as Error).message)) }
  }
  const creds = status?.credentials ?? {}
  // Non-WebAPI connections: [status key, display name, which .env settings / what uses it]
  const others: [string, string, string][] = [
    ['quicksearch', 'QuickSearch login', 'ERECRUIT_USER / ERECRUIT_PASS - Duplicate check, duplicate precheck and Quick search'],
    ['google', 'Google Address Validation', 'GOOGLE_MAPS_API_KEY'],
  ]
  return (
    <div className="space-y-6">
      <PageHead title="Settings & connections">
        Credentials live in <code>erecruit-hub/.env</code> (see <code>.env.example</code>). Values are never shown here - only whether they are set.
      </PageHead>
      <Card title={<><KeyIcon className="size-5 text-brand-600" />WebAPI tokens</>}>
        <div className="overflow-x-auto">
          <table className="min-w-full text-[15px]">
            <thead className="border-b border-slate-100"><tr>
              {['Target', 'Host', 'Auto-refresh (client ID/secret)', 'Current token', 'Expires', ''].map(h => <th key={h} className={TH}>{h}</th>)}
            </tr></thead>
            <tbody className="divide-y divide-slate-100">{Object.entries(status?.tokens ?? {}).map(([k, t]) => {
              // k is "environment:entity"; its credentials entry is the object form (see Status in api.ts)
              const c = creds[k] as { host: string; client_credentials: boolean } | undefined
              return (
                <tr key={k}>
                  <td className="px-4 py-3 font-display font-bold capitalize text-slate-800">{k.replace(':', ' / ')}</td>
                  <td className="px-4 py-3 text-sm text-slate-500">{c?.host}</td>
                  <td className="px-4 py-3">{c?.client_credentials ? <Badge value="OK" /> : <span className="text-slate-400">not set</span>}</td>
                  <td className="px-4 py-3">{t.source ?? <span className="text-slate-400">none</span>}</td>
                  <td className="px-4 py-3">{t.expires_in == null ? '-' : t.expires_in > 0 ? `${Math.round(t.expires_in / 60)} min` : <Badge value="EXPIRED" />}</td>
                  {/* only pasted tokens can be cleared; client-credential tokens are managed by the server */}
                  <td className="px-4 py-3">{t.source === 'pasted' && <button className="link" onClick={() => { const [e, n] = k.split(':'); api.clearToken(e as 'production', n as 'outsource').then(load).catch(x => setMsg(String(x))) }}>clear</button>}</td>
                </tr>)
            })}</tbody>
          </table>
        </div>
        <div className="mt-6 rounded-2xl bg-slate-50 p-5 ring-1 ring-slate-200">
          <h3 className="text-base">Paste a token</h3>
          <p className="mt-1 text-sm text-slate-500">Only needed without client credentials. Kept in memory until the server restarts. Tokens last about 10 minutes; with client credentials the hub refreshes them itself.</p>
          <div className="mt-4 space-y-4">
            <div className="form-row">
              <Field label="Environment"><select value={env} onChange={e => setEnv(e.target.value as 'production')}><option>production</option><option>test</option></select></Field>
              <Field label="Entity"><select value={ent} onChange={e => setEnt(e.target.value as 'outsource')}><option>outsource</option><option>crewforce</option></select></Field>
            </div>
            {/* type="password" keeps the token off screen; it is cleared from the form once saved */}
            <Field label="Bearer token"><input type="password" value={token} onChange={e => setToken(e.target.value)} placeholder="eyJ..." /></Field>
            <button className="btn-primary" disabled={!token} onClick={save}>Save token</button>
            {msg && <Alert>{msg}</Alert>}
          </div>
        </div>
      </Card>
      <Card title={<><LinkIcon className="size-5 text-leaf-600" />Other connections</>}>
        <div className="grid gap-4 md:grid-cols-3">
          {others.map(([key, name, detail]) => {
            const ok = !!creds[key]
            return (
              <div key={key} className={`rounded-2xl p-5 ring-1 ${ok ? 'bg-leaf-50 ring-leaf-200' : 'bg-slate-50 ring-slate-200'}`}>
                <div className="flex items-center gap-2">
                  {ok ? <CheckCircleIcon className="size-6 text-leaf-600" /> : <XCircleIcon className="size-6 text-slate-400" />}
                  <span className="font-display font-bold text-slate-800">{name}</span>
                </div>
                <div className="mt-2"><Badge value={ok ? 'OK' : 'NOT SET'} /></div>
                <p className="mt-2 text-sm text-slate-500">{detail}</p>
              </div>)
          })}
        </div>
      </Card>
    </div>
  )
}
