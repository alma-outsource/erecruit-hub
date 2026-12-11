// The live job page (/jobs/:id). A job runs in the background on the server; this page follows it:
//   - log lines and status changes arrive by server-sent events (one long-lived HTTP stream)
//   - result rows are fetched by polling while the job runs (they are too big to push on every change)
// When a dry run of a writing tool succeeds, it also offers "run LIVE" with the same file and settings.
import { ArrowDownTrayIcon, ArrowPathIcon, BoltIcon, CommandLineIcon, StopIcon, TableCellsIcon } from '@heroicons/react/24/outline'
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type Job, type LogLine } from '../api'
import { useMode } from '../mode'
import { LiveDialog, type LiveRequest } from './LiveDialog'
import { Alert, Badge, Card, DataTable, fmtSecs, toneOf, verdictColumn, type Tone } from './ui'

/** Live view of one job: progress, log (server-sent events), summary, results table, downloads. */
export function JobView({ jobId }: { jobId: string }) {
  const [job, setJob] = useState<Job | null>(null)
  const [logs, setLogs] = useState<LogLine[]>([])
  const [error, setError] = useState('')
  const [liveReq, setLiveReq] = useState<LiveRequest | null>(null)
  const logBox = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const { meta } = useMode()

  // Server-sent events: the browser keeps one stream open and the server pushes named events.
  //   'log'    -> one LogLine to append (the stream replays earlier lines first, so the log is complete)
  //   'status' -> the job without its rows (progress, stage, status, summary)
  // Re-runs when jobId changes, e.g. after "Run again" navigates to the new job.
  useEffect(() => {
    setLogs([])
    setJob(null)
    const es = new EventSource(`/api/jobs/${jobId}/events`)
    es.addEventListener('log', e => setLogs(l => [...l, JSON.parse((e as MessageEvent).data)]))
    es.addEventListener('status', e => {
      const d = JSON.parse((e as MessageEvent).data) as Job
      // status events carry no rows: keep the rows we already have from polling
      setJob(prev => ({ ...prev, ...d, rows: prev?.rows }))
      if (['succeeded', 'failed', 'cancelled'].includes(d.status)) {
        // finished: stop listening and fetch the full job once to get the final rows and files
        es.close()
        api.job(jobId).then(setJob).catch(err => setError(String(err)))
      }
    })
    // On a dropped stream (or unknown job), close it rather than let EventSource auto-reconnect,
    // and fall back to a one-off fetch; a 404 shows as an error.
    es.onerror = () => { es.close(); api.job(jobId).then(setJob).catch(err => setError(String(err))) }
    return () => es.close()
  }, [jobId])

  // Poll every 2 s while the job runs so the results table fills in as rows finish.
  // Keep the status from the event stream (p.status) so a slower poll can't flip a finished job back to
  // "running". A finished status from the poll is always taken, though: finished is final, and if the event
  // stream dropped mid-run the poll is the only way the page learns the job ended.
  useEffect(() => {
    if (!job || !['running', 'queued'].includes(job.status)) return
    const finished = (s: string) => ['succeeded', 'failed', 'cancelled'].includes(s)
    const t = setInterval(() => api.job(jobId)
      .then(j => setJob(p => ({ ...j, status: finished(j.status) ? j.status : (p?.status ?? j.status) })))
      .catch(() => {}), 2000)   // a missed poll is harmless; the next one retries
    return () => clearInterval(t)
  }, [job?.status, jobId])

  // keep the log scrolled to the end without moving the page
  useEffect(() => { const b = logBox.current; if (b) b.scrollTop = b.scrollHeight }, [logs.length])

  if (error) return <Alert tone="bad">{error}</Alert>
  if (!job) return <div className="animate-pulse text-slate-400">Loading job...</div>

  const tool = meta?.tools.find(t => t.name === job.tool)
  const running = job.status === 'running' || job.status === 'queued'
  // total is 0 until the job knows its row count: show a small sliver while running, a full bar when done
  const pct = job.total ? Math.round((job.done / job.total) * 100) : running ? 5 : 100
  // Treat anything that is not explicitly dry_run: false as a dry run (safe default for odd/old params).
  const wasDry = job.params.dry_run !== false
  // Offer "run LIVE" only after a SUCCESSFUL dry run of a tool that writes: the preview comes first.
  const canGoLive = tool?.writes && wasDry && job.status === 'succeeded'
  const bar = job.status === 'failed' ? 'bg-rose-500' : job.status === 'cancelled' ? 'bg-amber-400'
    : job.status === 'succeeded' ? 'bg-leaf-600' : 'bg-brand-600'

  // Open LiveDialog for a live re-run, showing the dry run's counts so the user sees the size of the change.
  // Entity / environment come from the job's own params, not the current toggles: the rerun reuses them.
  const goLive = () => {
    // what the dry run says a live run would do (non-zero counts only; "api calls" is bookkeeping, not a change)
    const counts = flatSummary(job.summary).filter(([k, v]) => typeof v === 'number' && v > 0 && !/api calls/i.test(k))
    setLiveReq({
      title: `Run "${tool?.title ?? job.tool}" live`, requireTyping: true, allowFirstOnly: true,
      entity: String(job.params.entity ?? 'outsource'), environment: String(job.params.environment ?? 'production'),
      details: <>
        <p>Same file (<b>{job.input_name}</b>) and settings as this dry run. The dry run found:</p>
        {counts.length ? (
          <ul className="mt-2 grid grid-cols-2 gap-2">
            {counts.map(([k, v]) => (
              <li key={k} className="rounded-lg bg-slate-50 px-3 py-2 ring-1 ring-slate-200">
                <span className="font-display text-lg font-bold text-navy-900">{String(v)}</span>
                <span className="ml-2 text-sm capitalize text-slate-500">{k}</span>
              </li>))}
          </ul>
        ) : <p className="mt-1 text-slate-500">no records to write.</p>}
      </>,
    })
  }

  // Called only from LiveDialog after LIVE was typed. confirm_live: true is required by the server
  // for any live run; limit is 1 when "only the first record" was ticked.
  const runLive = async (limit?: number) => {
    setLiveReq(null)
    try {
      const j = await api.rerun(job.id, { dry_run: false, confirm_live: true, limit })
      navigate(`/jobs/${j.id}`)
    } catch (e) { setError(String(e)) }
  }

  // The fact tiles under the title (target / mode / input / run by / time)
  const meta4: [string, string][] = [
    ['Target', `${String(job.params.entity ?? '-')} / ${String(job.params.environment ?? '-')}`],
    ['Mode', tool?.writes ? (wasDry ? 'Dry run' : 'LIVE') : 'Read-only'],
    ['Input', job.input_name || '-'],
    ['Run by', job.run_by || 'unknown'],
    ['Time', fmtSecs(job.elapsed)],
  ]

  return (
    <div className="space-y-6">
      <Card title={<><span className="text-2xl">{job.title}</span> <Badge value={job.status} /></>}
        actions={<>
          {running && <button className="btn" onClick={() => api.cancel(job.id).catch(e => setError(String(e)))}><StopIcon className="size-4" />Cancel</button>}
          {canGoLive && <button className="btn-danger" onClick={goLive}><BoltIcon className="size-4" />Preview looks right - run LIVE…</button>}
          {/* "Run again" is always a dry run, even for a job that ran live: repeating a write needs the LIVE flow */}
          {!running && <button className="btn" onClick={() => api.rerun(job.id, { dry_run: true }).then(j => navigate(`/jobs/${j.id}`)).catch(e => setError(String(e)))}>
            <ArrowPathIcon className="size-4" />Run again (dry)</button>}
        </>}>
        <dl className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-5">
          {meta4.map(([k, v]) => (
            <div key={k} className="rounded-xl bg-slate-50 px-4 py-2.5 ring-1 ring-slate-100">
              <dt className="font-display text-[11px] font-bold uppercase tracking-wider text-slate-400">{k}</dt>
              <dd className={`truncate font-display font-bold ${v === 'LIVE' ? 'text-rose-600' : 'text-slate-800'}`} title={v}>{v}</dd>
            </div>
          ))}
        </dl>
        <div className="h-3 overflow-hidden rounded-full bg-slate-100">
          <div className={`h-full rounded-full transition-all duration-500 ${bar} ${running ? 'animate-pulse' : ''}`} style={{ width: `${pct}%` }} />
        </div>
        <div className="mt-2 flex justify-between text-sm text-slate-500">
          <span>{job.stage}</span><span className="font-display font-bold">{job.total ? `${job.done}/${job.total} · ${pct}%` : ''}</span>
        </div>
        {job.error && <Alert tone="bad">{job.error}</Alert>}
        {/* the outcome line is only meaningful once all rows are in */}
        {!running && <Outcome job={job} />}
        {tool?.writes && wasDry && job.status === 'succeeded' &&
          <Alert tone="info"><b>Dry run:</b> nothing was written. Counts show what a live run would create or change.</Alert>}
        {Object.keys(job.summary).length > 0 && <Summary data={job.summary} />}
        {job.artifacts.length > 0 && (
          <div className="mt-5 flex flex-wrap gap-2">
            {job.artifacts.map(a => (
              <a key={a} href={api.fileUrl(job.id, a)} download
                className="inline-flex items-center gap-2 rounded-xl bg-brand-50 px-3 py-2 font-display text-sm font-bold text-brand-700 ring-1 ring-brand-200 transition hover:bg-brand-600 hover:text-white">
                <ArrowDownTrayIcon className="size-4" />{a}
              </a>))}
          </div>
        )}
      </Card>
      <Card title={<><TableCellsIcon className="size-5 text-brand-600" />Results ({job.row_count})</>}>
        <DataTable columns={job.columns} rows={job.rows ?? []} />
      </Card>
      <Card title={<><CommandLineIcon className="size-5 text-leaf-600" />Log</>}>
        {/* terminal-style log; warnings amber, errors red */}
        <div ref={logBox} className="max-h-96 overflow-auto rounded-xl bg-slate-950 p-4 font-mono text-[12.5px] leading-6 text-slate-200">
          {logs.length === 0 && <div className="text-slate-500">Waiting for output…</div>}
          {logs.map(l => (
            <div key={l.seq} className={l.level === 'error' ? 'text-rose-400' : l.level === 'warn' ? 'text-amber-300' : ''}>
              <span className="mr-3 text-leaf-400/70">{new Date(l.ts * 1000).toLocaleTimeString()}</span>{l.msg}
            </div>))}
        </div>
      </Card>
      <LiveDialog request={liveReq} onCancel={() => setLiveReq(null)} onConfirm={({ limit }) => runLive(limit)} />
    </div>
  )
}

// Summary tile colours: the usual tones plus 'quiet' (grey) for zeros and yes/no flags.
const STAT: Record<string, string> = {
  good: 'border-leaf-600 text-leaf-700', bad: 'border-rose-500 text-rose-600', warn: 'border-amber-500 text-amber-600',
  info: 'border-brand-600 text-brand-700', plain: 'border-navy-900 text-navy-900', quiet: 'border-slate-200 text-slate-400',
}

/**
 * Flatten the job summary one level for display: { created: 5, verdicts: { NEW: 3 } } becomes
 * [["created", 5], ["verdicts: NEW", 3]]. Underscores in keys become spaces.
 */
function flatSummary(data: Record<string, unknown>): [string, unknown][] {
  const flat: [string, unknown][] = []
  for (const [k, v] of Object.entries(data)) {
    if (v && typeof v === 'object') for (const [k2, v2] of Object.entries(v)) flat.push([`${k.replaceAll('_', ' ')}: ${k2}`, v2])
    else flat.push([k.replaceAll('_', ' '), v])
  }
  return flat
}

// Order of groups in the Outcome line: successes first, problems last.
const TONE_ORDER: Tone[] = ['good', 'info', 'plain', 'warn', 'bad']
const OUTCOME_TEXT: Record<Tone, string> = {
  good: 'text-leaf-700', info: 'text-brand-700', plain: 'text-navy-900', warn: 'text-amber-600', bad: 'text-rose-600',
}

/** One line answer ("182 NEW · 12 EXISTS · 3 REVIEW") plus a download of the rows that need attention. */
function Outcome({ job }: { job: Job }) {
  const rows = job.rows ?? []
  const col = verdictColumn(job.columns)
  // 'Company' is only the verdict for the company loader, whose summary tiles already count created /
  // skipped / errors - an "OK · REUSED" line there just repeats them, so it gets no Outcome box.
  if (!col || col === 'Company' || !rows.length) return null
  // "NOT SENT: missing owner" and "NOT SENT: missing state" are one group
  const groupOf = (r: Record<string, unknown>) => String(r[col] ?? '').split(/[:(]/)[0].trim() || '(blank)'
  const groups = new Map<string, Record<string, unknown>[]>()
  for (const r of rows) {
    const g = groupOf(r)
    groups.set(g, [...(groups.get(g) ?? []), r])
  }
  const sorted = [...groups.entries()].sort((a, b) =>
    TONE_ORDER.indexOf(toneOf(a[0])) - TONE_ORDER.indexOf(toneOf(b[0])) || b[1].length - a[1].length)
  // REUSED (company row shared by a second contact) and WOULD ... (dry-run preview) are expected, not problems
  // They are amber so they stand out in the table, but a dry run full of "WOULD CREATE" is the normal,
  // good result, so they get no "download these rows" button and don't block "Nothing needs a second look".
  const attention = sorted.filter(([g]) => ['warn', 'bad'].includes(toneOf(g)) && !/^(REUSED|WOULD)\b/i.test(g))

  return (
    <div className="mt-5 rounded-xl bg-slate-50 p-4 ring-1 ring-slate-200">
      <div className="font-display text-xs font-bold uppercase tracking-wider text-slate-400">Outcome · {col}</div>
      <p className="mt-1 font-display text-xl font-bold">
        {sorted.map(([g, rs], i) => (
          <span key={g}>
            {i > 0 && <span className="mx-2 text-slate-300">·</span>}
            <span className={OUTCOME_TEXT[toneOf(g)]}>{rs.length} {g}</span>
          </span>))}
      </p>
      {attention.length > 0 ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {attention.map(([g, rs]) => (
            <button key={g} type="button" className="btn" onClick={() => downloadCsv(`${job.id}_${g.replace(/\W+/g, '_')}.csv`, job.columns, rs)}>
              <ArrowDownTrayIcon className="size-4" />Download the {rs.length} {g} row{rs.length === 1 ? '' : 's'}
            </button>))}
        </div>
      ) : <p className="mt-1 text-sm text-leaf-700">Nothing needs a second look.</p>}
    </div>
  )
}

/** Save rows as a CSV file in the browser (no server round trip). */
function downloadCsv(name: string, columns: string[], rows: Record<string, unknown>[]) {
  // standard CSV quoting: wrap in quotes and double any quotes when the value has a comma, quote or newline
  const cell = (v: unknown) => {
    const s = String(v ?? '')
    return /[",\n\r]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s
  }
  const text = [columns.map(cell).join(','), ...rows.map(r => columns.map(c => cell(r[c])).join(','))].join('\r\n')
  // BOM so Excel opens it as UTF-8
  const url = URL.createObjectURL(new Blob(['﻿' + text], { type: 'text/csv;charset=utf-8' }))
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)  // free the blob once the download has started
}

/** Grid of count tiles from job.summary, each with a coloured left edge. */
function Summary({ data }: { data: Record<string, unknown> }) {
  const flat = flatSummary(data)
  return (
    <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
      {flat.map(([k, v]) => {
        // colour the tile from its label (e.g. "verdicts: EXISTS" -> red, "created" -> green)
        const label = k.split(': ').pop() ?? k
        // zeros and yes/no flags are not news: keep them grey so real counts stand out
        // Otherwise: first try the verdict word (toneOf), then fall back to keywords in the label.
        const tone = v === 0 || v === '0' || typeof v === 'boolean' ? 'quiet'
          : toneOf(label) !== 'plain' ? toneOf(label)
          : /fail|error|exist|invalid|not valid/i.test(k) ? 'bad' : /creat|\bnew\b|\bok\b|valid|updated/i.test(k) ? 'good'
          : /skip|review/i.test(k) ? 'warn' : 'plain'
        return (
          <div key={k} className={`rounded-xl border-l-4 bg-white p-4 ring-1 ring-slate-200 ${STAT[tone]}`}>
            <div className="font-display text-xl font-bold leading-none">{typeof v === 'boolean' ? (v ? 'Yes' : 'No') : String(v)}</div>
            <div className="mt-1.5 text-sm capitalize text-slate-500">{k}</div>
          </div>
        )
      })}
    </div>
  )
}
