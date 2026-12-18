// Shared frame for every file-driven tool page (pages/tools.tsx). Each tool page only supplies its
// options as children plus the matching `params`; this file handles the file upload and preview,
// connection warnings, the Live confirmation, starting the job and the "recent runs" list.
import { ArrowDownTrayIcon, BoltIcon, ClockIcon, EyeIcon, InformationCircleIcon, LinkSlashIcon, PlayIcon } from '@heroicons/react/24/outline'
import { useEffect, useState, type ReactNode } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api, type Inspection, type Job, type Status } from '../api'
import { useMode } from '../mode'
import { missingConnections } from '../requirements'
import { LiveDialog, type LiveRequest } from './LiveDialog'
import { Alert, Badge, Card, DataTable, FileDrop, Field, fmtTime, ModePill, PageHead, Step } from './ui'

/**
 * Shared page frame for every file-driven tool:
 *   1. pick a file -> instant preview (sheet, columns, first rows)
 *   2. tool-specific options (children)
 *   3. Start -> a background job; the job page shows progress and results
 * The global toggles (environment / entity / dry run) are merged into the params here.
 */
export function ToolPage({ tool, intro, accept, params, children, validate, template }: {
  tool: string                       // backend tool name, e.g. 'load-companies'
  intro: ReactNode                   // paragraph under the page title
  accept?: string                    // file types for the picker
  params: Record<string, unknown>    // tool-specific options, sent with the job
  children?: ReactNode               // the option controls (step 2)
  validate?: () => string | null     // returns an error message to block the run, or null
  template?: ReactNode               // "expected columns" note under the file drop
}) {
  const { environment, entity, dryRun, meta } = useMode()
  const info = meta?.tools.find(t => t.name === tool)
  // A file handed over by the Sanitize page ("Open in ... (dry run)") arrives in the router state.
  const handedOver = (useLocation().state as { file?: File; from?: string } | null)
  const [file, setFile] = useState<File | null>(handedOver?.file ?? null)
  const [sheet, setSheet] = useState('')
  const [preview, setPreview] = useState<Inspection | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [recent, setRecent] = useState<Job[]>([])
  const [status, setStatus] = useState<Status | null>(null)       // connections, for the "Not connected" warning
  const [liveReq, setLiveReq] = useState<LiveRequest | null>(null) // non-null = LiveDialog open
  const navigate = useNavigate()

  // Non-essential extras: if these calls fail the page still works, so errors are ignored.
  useEffect(() => { api.jobs(tool).then(j => setRecent(j.slice(0, 5))).catch(() => {}) }, [tool])
  useEffect(() => { api.status().then(setStatus).catch(() => {}) }, [])
  // Re-inspect whenever the file or chosen sheet changes, so the preview always matches what will run.
  useEffect(() => {
    setPreview(null)
    setErr('')
    if (!file) return
    api.inspect(file, sheet).then(setPreview).catch(e => setErr(String(e.message ?? e)))
  }, [file, sheet])

  // A run is live only if the tool can write AND the global toggle is on Live. Read-only tools are
  // always treated as dry, whatever the toggle says. Until meta loads, assume read-only (no Live UI).
  const writes = info?.writes ?? false
  const live = writes && !dryRun
  const missing = missingConnections(tool, params, { live, environment, entity, status })

  const start = () => {
    if (!file) return setErr('Choose a file first.')
    const problem = validate?.()
    if (problem) return setErr(problem)
    if (!live) return void launch()   // dry runs and read-only checks start straight away
    // Live: open LiveDialog first. The user must type LIVE and may choose "only the first record";
    // the dialog's onConfirm then calls launch(limit).
    setLiveReq({
      title: `Run "${info?.title ?? tool}" live`, entity, environment, requireTyping: true, allowFirstOnly: true,
      details: <>
        <p>Every row in <b>{file.name}</b>{preview ? <> ({preview.row_count} data rows)</> : null} will be sent to Erecruit.</p>
        <p className="mt-2 text-sm text-slate-500">Haven't done a dry run of this file? Cancel, switch Run mode to Dry run, and check the counts first.</p>
      </>,
    })
  }

  const launch = async (limit?: number) => {
    if (!file) return
    setLiveReq(null)
    setBusy(true)
    try {
      // Merge the tool's own options with the global toggles here, in one place, so no tool page can
      // forget them. They come last so a tool's params can never override environment / entity / dry_run.
      // confirm_live is the server-side safety latch: the backend refuses a live run without it.
      // limit is 1 for "only the first record", otherwise undefined (dropped by JSON = all rows).
      const job = await api.startJob(tool, file, {
        ...params, sheet: sheet || undefined, environment, entity, dry_run: !live, confirm_live: live, limit,
      })
      navigate(`/jobs/${job.id}`)  // the job runs in the background; follow it on its own page
    } catch (e) {
      setErr(String((e as Error).message ?? e))
    } finally { setBusy(false) }
  }

  return (
    <div className="space-y-6">
      <PageHead title={info?.title ?? tool} pill={<ModePill mode={!writes ? 'ro' : live ? 'live' : 'dry'} />}
        actions={
          <a href={api.templateUrl(tool)} download className="btn" title="Blank xlsx with the right column headers and an Instructions sheet">
            <ArrowDownTrayIcon className="size-4" />Download xlsx template
          </a>}>{intro}</PageHead>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card title={<Step n={1}>Input file</Step>}>
          {/* a new file resets the sheet choice: the old sheet name may not exist in it */}
          <FileDrop file={file} onFile={f => { setFile(f); setSheet('') }} accept={accept} />
          {handedOver?.from === 'sanitize' && file === handedOver.file &&
            <Alert tone="good">Cleaned by Sanitize. Run the dry run and check the counts before going live.</Alert>}
          {/* sheet picker only for workbooks with several sheets; until one is picked, show the server's choice */}
          {preview && preview.sheets.length > 1 && (
            <div className="mt-4"><Field label="Sheet">
              <select value={sheet || preview.sheet} onChange={e => setSheet(e.target.value)}>
                {preview.sheets.map(s => <option key={s}>{s}</option>)}
              </select>
            </Field></div>
          )}
          {preview && (
            <div className="mt-3 text-sm text-slate-500">
              {preview.note ?? <><b className="text-slate-700">{preview.row_count}</b> data rows, <b className="text-slate-700">{preview.headers.length}</b> columns on sheet "{preview.sheet}".</>}
              {/* catch the common mistake of dropping a file on the wrong tool's page */}
              {preview.suggested_tool && preview.suggested_tool !== tool &&
                <Alert tone="warn">This file looks like input for <b>{meta?.tools.find(t => t.name === preview.suggested_tool)?.title}</b>.</Alert>}
            </div>
          )}
          {template && (
            <div className="mt-4 flex gap-3 rounded-xl bg-slate-50 p-4 text-sm text-slate-600 ring-1 ring-slate-100">
              <InformationCircleIcon className="size-5 shrink-0 text-brand-500" /><div>{template}</div>
            </div>
          )}
        </Card>
        <Card title={<Step n={2}>Options</Step>}>
          <div className="space-y-4">{children}</div>
          {/* Repeat where the run will go, right next to the Run button, so the target is never a surprise. */}
          <div className="mt-6 flex flex-wrap items-center gap-2 rounded-xl bg-slate-50 px-4 py-3 text-sm ring-1 ring-slate-100">
            <span className="font-display font-bold text-slate-400">Target</span>
            <span className="rounded-full bg-brand-100 px-2.5 py-0.5 font-display text-xs font-bold capitalize text-brand-700">{entity}</span>
            <span className="rounded-full bg-leaf-100 px-2.5 py-0.5 font-display text-xs font-bold capitalize text-leaf-800">{environment}</span>
            {writes && <span className={`rounded-full px-2.5 py-0.5 font-display text-xs font-bold ${live ? 'bg-rose-600 text-white' : 'bg-slate-200 text-slate-600'}`}>{live ? 'LIVE' : 'dry run'}</span>}
            {writes && <span className="text-slate-400">change with the toggles at the top</span>}
          </div>
          {/* Warn before Run instead of failing after it (see requirements.ts). Run is not blocked. */}
          {missing.length > 0 && (
            <div className="mt-4 rounded-xl bg-amber-50 p-4 text-sm ring-1 ring-amber-200">
              <div className="flex items-center gap-2 font-display font-bold text-amber-800">
                <LinkSlashIcon className="size-5" />Not connected - this run will fail
              </div>
              <ul className="mt-2 space-y-1 text-amber-900">
                {missing.map(m => <li key={m.key}><b>{m.label}</b> <span className="text-amber-700">- {m.fix}</span></li>)}
              </ul>
              <Link to="/settings" className="mt-2 inline-block font-display font-bold">Open Settings →</Link>
            </div>
          )}
          {err && <Alert tone="bad">{err}</Alert>}
          {/* red + bolt when live, so the button itself says what will happen */}
          <button className={`${live ? 'btn-danger' : 'btn-primary'} mt-4 w-full py-3 text-base`} disabled={!file || busy} onClick={start}>
            {live ? <BoltIcon className="size-5" /> : writes ? <EyeIcon className="size-5" /> : <PlayIcon className="size-5" />}
            {busy ? 'Starting...' : !writes ? 'Run check' : live ? 'Run LIVE' : 'Run dry run (preview)'}
          </button>
        </Card>
      </div>
      {preview && preview.headers.length > 0 && (
        <Card title={`Preview - first ${preview.rows.length} rows`}>
          {/* verdictKeys={[]}: this is raw input, so a column named e.g. "Company" must not render as badges */}
          <DataTable columns={preview.headers} rows={preview.rows} pageSize={10} verdictKeys={[]} />
        </Card>
      )}
      {recent.length > 0 && (
        <Card title={<><ClockIcon className="size-5 text-brand-600" />Recent runs</>}>
          <ul className="divide-y divide-slate-100">
            {recent.map(j => (
              <li key={j.id}>
                <Link to={`/jobs/${j.id}`} className="-mx-2 flex items-center gap-3 rounded-lg px-2 py-2.5 hover:bg-brand-50/60">
                  <span className="font-display font-bold text-slate-800">{j.title}</span>
                  <Badge value={j.status} />
                  <span className="ml-auto text-sm text-slate-400">{fmtTime(j.created)}</span>
                </Link>
              </li>))}
          </ul>
        </Card>
      )}
      <LiveDialog request={liveReq} onCancel={() => setLiveReq(null)} onConfirm={({ limit }) => launch(limit)} />
    </div>
  )
}
