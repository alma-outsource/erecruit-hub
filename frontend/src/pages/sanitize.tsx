// Sanitize: turn any company/contact spreadsheet into the exact template a loader reads.
//   1. file + the action the person wants (which tool the file is for)
//   2. what each column holds: suggested by the server, confirmed or changed here
//   3. optional QuickSearch: companies already in Erecruit go to "Add contacts" with their Company ID
//   4. the cleaned outputs, with problems marked on each cell: download, or open in the tool (dry run)
// Nothing on this page writes to Erecruit. See backend services/sanitize.py.
import {
  ArrowDownTrayIcon, ArrowRightIcon, ExclamationTriangleIcon, MagnifyingGlassIcon,
} from '@heroicons/react/24/outline'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  api, type SanitizeAnalysis, type SanitizeBranch, type SanitizeChoices, type SanitizeCompany, type SanitizeOffice,
  type SanitizeOutput, type SanitizePreview,
} from '../api'
import { Alert, Badge, Card, Field, FileDrop, PageHead, Step } from '../components/ui'
import { useMode } from '../mode'

// Tool -> its page. Must match the routes in main.tsx.
const TOOL_ROUTES: Record<string, string> = { 'load-companies': '/load/companies', 'load-contacts': '/load/contacts' }

// Same idea as the loaders' check (services/common.py LOADABLE_LOOKING): an ignored column with a header
// like this almost certainly holds data the person meant to load.
const LOOKS_LIKE_DATA = /email|mobile|cellphone|phone|direct|role|title|firstname|lastname|contactname|fullname|person|address|street|city|location|zip|postal|website|mainline|company|name|target/
const key = (h: string) => h.toLowerCase().replace(/[^a-z0-9]/g, '')

export function SanitizePage() {
  const { environment, entity, meta, setDryRun } = useMode()
  const navigate = useNavigate()
  const [file, setFile] = useState<File | null>(null)
  const [sheet, setSheet] = useState('')
  const [tool, setTool] = useState('load-companies')
  const [analysis, setAnalysis] = useState<SanitizeAnalysis | null>(null)
  const [mapping, setMapping] = useState<Record<string, string>>({})
  const [defaultOwner, setDefaultOwner] = useState('')
  const [branches, setBranches] = useState<Record<string, SanitizeCompany>>({})   // QuickSearch results per company
  const [decisions, setDecisions] = useState<Record<string, string>>({})            // office key -> Company ID / 'new'
  const [searchNames, setSearchNames] = useState<Record<string, string>>({})        // company key -> other name to search
  const [checking, setChecking] = useState(false)
  const [preview, setPreview] = useState<SanitizePreview | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')   // output tool being built ('' = none)

  // New file or sheet: read the columns and take the server's suggested mapping. Earlier choices are reset.
  useEffect(() => {
    setAnalysis(null); setPreview(null); setBranches({}); setDecisions({}); setSearchNames({}); setErr('')
    if (!file) return
    api.sanitizeAnalyze(file, sheet).then(a => {
      setAnalysis(a)
      setMapping(a.mapping)
      if (a.suggested_tool && a.supported_tools.includes(a.suggested_tool)) setTool(a.suggested_tool)
    }).catch(e => setErr(String(e.message ?? e)))
  }, [file, sheet])

  const choices: SanitizeChoices = useMemo(() => ({ sheet, mapping, defaultOwner, branches, decisions }),
    [sheet, mapping, defaultOwner, branches, decisions])

  // Rebuild the preview shortly after any choice changes (debounced so a run of dropdown changes is one call).
  useEffect(() => {
    if (!file || !analysis) return
    const t = setTimeout(() => {
      api.sanitizePreview(file, choices).then(p => { setPreview(p); setErr('') })
        .catch(e => { setPreview(null); setErr(String(e.message ?? e)) })
    }, 350)
    return () => clearTimeout(t)
  }, [file, analysis, choices])

  const groups = useMemo(() => {
    const g: Record<string, { key: string; label: string }[]> = {}
    for (const f of analysis?.fields ?? []) (g[f.group] ??= []).push(f)
    return g
  }, [analysis])
  // Fields chosen for more than one column: only the leftmost is used, so say so on the others.
  const firstFor = useMemo(() => {
    const m: Record<string, string> = {}
    for (const h of analysis?.headers ?? []) if (mapping[h] && !(mapping[h] in m)) m[mapping[h]] = h
    return m
  }, [analysis, mapping])
  const dropped = (analysis?.headers ?? []).filter(h =>
    !mapping[h] && (analysis?.samples[h]?.filled ?? 0) > 0 && LOOKS_LIKE_DATA.test(key(h)))

  // Searches are cached for 10 minutes on the server, so "search again" for one company re-runs them all cheaply.
  const check = async (names = searchNames) => {
    if (!file) return
    setChecking(true); setErr(''); setSearchNames(names)
    try { setBranches((await api.sanitizeBranches(file, choices, environment, entity, names)).companies) }
    catch (e) { setErr(String((e as Error).message ?? e)) }
    finally { setChecking(false) }
  }

  const build = async (out: SanitizeOutput, open: boolean) => {
    if (!file) return
    setBusy(out.tool); setErr('')
    try {
      const cleaned = await api.sanitizeBuild(file, choices, out.tool)
      if (open) {
        setDryRun(true)  // a cleaned file always starts with a dry run, whatever the toggle said
        navigate(TOOL_ROUTES[out.tool], { state: { file: cleaned, from: 'sanitize' } })
      } else {
        const a = document.createElement('a')
        a.href = URL.createObjectURL(cleaned)
        a.download = cleaned.name
        a.click()
        URL.revokeObjectURL(a.href)
      }
    } catch (e) { setErr(String((e as Error).message ?? e)) }
    finally { setBusy('') }
  }

  const toolTitle = (name: string) => meta?.tools.find(t => t.name === name)?.title ?? name

  return (
    <div className="space-y-6">
      <PageHead title="Sanitize a sheet" pill={<span className="rounded-full bg-sky-100 px-3 py-1 font-display text-xs font-bold text-sky-700 ring-1 ring-sky-200">Read-only</span>}>
        Turn any list of companies and contacts (ZoomInfo exports, prospect lists, callsheets) into the exact
        template a loader reads. You check what each column holds; the cleaned file then goes through the tool's
        dry run. Nothing here changes Erecruit.
      </PageHead>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title={<Step n={1}>Sheet and action</Step>}>
          <FileDrop file={file} onFile={f => { setFile(f); setSheet('') }} />
          {analysis && analysis.sheets.length > 1 && (
            <div className="mt-4"><Field label="Sheet">
              <select value={sheet || analysis.sheet} onChange={e => setSheet(e.target.value)}>
                {analysis.sheets.map(s => <option key={s}>{s}</option>)}
              </select>
            </Field></div>
          )}
          {analysis && (
            <p className="mt-3 text-sm text-slate-500">
              <b className="text-slate-700">{analysis.row_count}</b> rows, <b className="text-slate-700">{analysis.headers.length}</b> columns.
              {analysis.header_row > 1 && <> Headers found on row {analysis.header_row}; the title rows above it are skipped.</>}
            </p>
          )}
        </Card>
        <Card title={<Step n={2}>What do you want to do?</Step>}>
          <div className="space-y-4">
            <Field label="Action" hint="Companies already in Erecruit are moved to Add contacts to companies when you run the check in step 4.">
              <select value={tool} onChange={e => setTool(e.target.value)}>
                {(meta?.tools ?? []).filter(t => t.writes).map(t => (
                  <option key={t.name} value={t.name} disabled={!(analysis?.supported_tools ?? ['load-companies', 'load-contacts']).includes(t.name)}>
                    {t.title}{['load-companies', 'load-contacts'].includes(t.name) ? '' : ' (not yet)'}
                  </option>))}
              </select>
            </Field>
            <Field label="Owner for rows without one" hint="Leave blank to keep the sheet's own owner column (or no owner).">
              <select value={defaultOwner} onChange={e => setDefaultOwner(e.target.value)}>
                <option value="">No default owner</option>
                {(meta?.lookups.owners ?? []).map(o => <option key={o}>{o}</option>)}
              </select>
            </Field>
          </div>
        </Card>
      </div>

      {err && <Alert tone="bad">{err}</Alert>}

      {analysis && (
        <Card title={<Step n={3}>What does each column hold?</Step>}>
          <p className="mb-4 text-sm text-slate-500">Suggested from the column names. Check each one against its sample values and fix any that are wrong.</p>
          {dropped.length > 0 && (
            <Alert tone="warn">
              <ExclamationTriangleIcon className="mr-1 inline size-5" />
              These columns look like data but are set to <b>Ignore</b>, so they would be dropped: <b>{dropped.join(', ')}</b>.
            </Alert>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead><tr className="border-b border-slate-200 font-display text-slate-500">
                <th className="py-2 pr-4">Column in your sheet</th><th className="py-2 pr-4">Sample values</th><th className="py-2">Holds</th>
              </tr></thead>
              <tbody>
                {analysis.headers.map(h => {
                  const s = analysis.samples[h]
                  const dup = mapping[h] && firstFor[mapping[h]] !== h
                  const warn = dropped.includes(h)
                  return (
                    <tr key={h} className={`border-b border-slate-100 ${warn ? 'bg-amber-50' : ''}`}>
                      <td className="py-2 pr-4 font-display font-bold text-slate-800">{h}</td>
                      <td className="max-w-md py-2 pr-4 text-slate-500">
                        {s?.values.length ? s.values.join(' · ') : <i className="text-slate-300">empty</i>}
                      </td>
                      <td className="py-2">
                        <select value={mapping[h] ?? ''} onChange={e => setMapping({ ...mapping, [h]: e.target.value })}
                          className={`min-w-72 ${mapping[h] ? '' : 'text-slate-400'}`}>
                          <option value="">Ignore</option>
                          {Object.entries(groups).map(([g, fs]) => (
                            <optgroup key={g} label={g}>
                              {fs.map(f => <option key={f.key} value={f.key}>{f.label}</option>)}
                            </optgroup>))}
                        </select>
                        {dup && <div className="mt-1 text-xs text-amber-700">Also chosen for "{firstFor[mapping[h]]}"; only that column is used.</div>}
                      </td>
                    </tr>)
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {analysis && (
        <Card title={<Step n={4}>Which branch does each office go on?</Step>}
          actions={<button className="btn" onClick={() => check()} disabled={checking || !Object.values(mapping).includes('company')}>
            <MagnifyingGlassIcon className="size-4" />{checking ? 'Checking...' : Object.keys(branches).length ? 'Check again' : 'Check Erecruit'}
          </button>}>
          <p className="text-sm text-slate-500">
            Read-only. Searches every company on the list with QuickSearch, then matches each office (the contact's
            office city and state) to a <b className="capitalize">{entity}</b> ({environment}) record in the <b>same city</b>.
            One match is picked for you; several, or a Do Not Service one, wait for you. No match means a new branch.
            Nearby cities are listed but never picked.
          </p>
          {preview && preview.offices.length > 0 &&
            <Offices offices={preview.offices} branches={branches} decide={(k, v) => setDecisions({ ...decisions, [k]: v })}
              searchAgain={(k, name) => check({ ...searchNames, [k]: name })} checking={checking} />}
        </Card>
      )}

      {preview && <Outputs preview={preview} tool={tool} busy={busy} build={build} toolTitle={toolTitle} />}
    </div>
  )
}

const branchLabel = (b: SanitizeBranch) =>
  `#${b.id} ${b.name}, ${b.city || '?'} ${b.state}${b.status ? ` (${b.status})` : ''}${b.owner ? `, ${b.owner}` : ''}`

/** Step 4's table: one row per office, with where its contacts go. Offices needing a look come first. */
function Offices({ offices, branches, decide, searchAgain, checking }: {
  offices: SanitizeOffice[]; branches: Record<string, SanitizeCompany>; checking: boolean
  decide: (key: string, value: string) => void; searchAgain: (companyKey: string, name: string) => void
}) {
  const [all, setAll] = useState(false)
  const [names, setNames] = useState<Record<string, string>>({})
  const needs = (o: SanitizeOffice) => !o.decision || o.decision === 'new' || o.decision !== o.auto
  const counts = {
    existing: offices.filter(o => o.decision && o.decision !== 'new').length,
    new: offices.filter(o => o.decision === 'new').length,
    open: offices.filter(o => !o.decision).length,
  }
  const shown = [...offices].sort((a, b) => Number(!!b.decision === false) - Number(!!a.decision === false))
    .filter(o => all || needs(o))
  const empty = Object.entries(branches).filter(([, c]) => c.hits.length === 0)
  return (
    <div className="mt-4 space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Badge value={`OK ${counts.existing} on an existing branch`} />
        <Badge value={`NEW ${counts.new} new branch(es)`} />
        {counts.open > 0 && <Badge value={`REVIEW ${counts.open} need you to choose`} />}
        <button className="ml-auto font-display font-bold text-brand-600" onClick={() => setAll(!all)}>
          {all ? 'Show only offices to look at' : `Show all ${offices.length} offices`}
        </button>
      </div>
      {empty.length > 0 && (
        <div className="rounded-xl bg-amber-50 p-4 text-sm ring-1 ring-amber-200">
          <p className="font-display font-bold text-amber-800">Nothing found for {empty.length} compan{empty.length === 1 ? 'y' : 'ies'}</p>
          <p className="mb-3 text-amber-900">Usually a short or informal name ("DPR", "FSG"), not a new company. Try the full name.</p>
          <div className="space-y-2">
            {empty.map(([k, c]) => (
              <div key={k} className="flex flex-wrap items-center gap-2">
                <span className="w-48 font-display font-bold">{c.company}</span>
                <input className="w-64" placeholder="Full company name, as in Erecruit" value={names[k] ?? ''}
                  onChange={e => setNames({ ...names, [k]: e.target.value })} />
                <button className="btn" disabled={checking || !names[k]?.trim()} onClick={() => searchAgain(k, names[k].trim())}>Search again</button>
                {c.search !== c.company && <span className="text-amber-800">searched as "{c.search}"</span>}
                {c.error && <span className="text-rose-700">{c.error}</span>}
              </div>))}
          </div>
        </div>
      )}
      {shown.length === 0 ? <p className="text-sm text-leaf-700">Every office matched exactly one branch in its city.</p> : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead><tr className="border-b border-slate-200 font-display text-slate-500">
              <th className="py-2 pr-3">Company</th><th className="py-2 pr-3">Office</th><th className="py-2 pr-3">Rows</th>
              <th className="py-2 pr-3">Contacts go on</th><th className="py-2">Why</th>
            </tr></thead>
            <tbody>
              {shown.map(o => (
                <tr key={o.key} className={`border-b border-slate-100 align-top ${o.decision ? '' : 'bg-amber-50'}`}>
                  <td className="py-2 pr-3 font-display font-bold text-slate-800">{o.company}</td>
                  <td className="whitespace-nowrap py-2 pr-3">{o.city || '?'}, {o.state || '?'}</td>
                  <td className="py-2 pr-3 text-slate-400">{o.rows.join(', ')}</td>
                  <td className="py-2 pr-3">
                    <select className="min-w-80" value={o.decision} onChange={e => decide(o.key, e.target.value)}>
                      <option value="" disabled>Choose...</option>
                      <option value="new">Create a new branch in {o.city || 'this city'}</option>
                      {o.candidates.map(b => <option key={b.id} value={b.id}>{branchLabel(b)}</option>)}
                    </select>
                  </td>
                  <td className="py-2 text-slate-500">
                    {o.reason}
                    {o.decision !== o.auto && o.auto && <span className="text-brand-700"> (changed by you)</span>}
                    {o.other_entities.length > 0 &&
                      <div className="text-xs text-slate-400">Also in {[...new Set(o.other_entities.map(b => b.entity))].join(', ')}</div>}
                  </td>
                </tr>))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/** Step 5: one card per cleaned output, chosen action first. */
function Outputs({ preview, tool, busy, build, toolTitle }: {
  preview: SanitizePreview; tool: string; busy: string
  build: (o: SanitizeOutput, open: boolean) => void; toolTitle: (t: string) => string
}) {
  const outs = [...preview.outputs].sort((a, b) => Number(b.tool === tool) - Number(a.tool === tool))
  return (
    <>
      {outs.length === 0 && <Alert tone="warn">Nothing to load: no row has a company name or Company ID. Check the mapping above.</Alert>}
      {outs.length > 0 && !outs.some(o => o.tool === tool) && (
        <Alert tone="info">Nothing in this sheet goes to <b>{toolTitle(tool)}</b>; everything is below under {outs.map(o => o.title).join(' and ')}.</Alert>
      )}
      {outs.map((o, i) => (
        <Card key={o.tool}
          title={<Step n={5 + i}>Cleaned file for {o.title}</Step>}
          actions={<>
            <button className="btn" disabled={!!busy} onClick={() => build(o, false)}><ArrowDownTrayIcon className="size-4" />Download xlsx</button>
            <button className="btn-primary" disabled={!!busy} onClick={() => build(o, true)}>
              {busy === o.tool ? 'Building...' : <>Open in {o.title} (dry run)<ArrowRightIcon className="size-4" /></>}
            </button>
          </>}>
          <p className="mb-3 text-sm text-slate-500">
            <b className="text-slate-700">{o.rows.length}</b> rows in the template layout.{' '}
            {o.problem_count > 0
              ? <span className="text-amber-800"><b>{o.problem_count}</b> cell(s) need a look: they are highlighted, hover for why. The download lists them on a Problems sheet.</span>
              : <span className="text-leaf-700">No problems found.</span>}
          </p>
          <OutputTable o={o} />
        </Card>
      ))}
      {preview.notes.length > 0 && (
        <Card title="Notes">
          <ul className="space-y-1.5 text-sm text-slate-600">
            {preview.notes.map((n, i) => <li key={i}><span className="font-display font-bold text-slate-400">Row {n.rows.join(', ')}</span> {n.message}</li>)}
          </ul>
        </Card>
      )}
    </>
  )
}

/** The output rows; columns that are blank in every row are hidden to keep it readable. */
function OutputTable({ o }: { o: SanitizeOutput }) {
  const [all, setAll] = useState(false)
  const cols = o.columns.filter(c => o.rows.some((r, i) => r[c] || o.issues[i][c]))
  const shown = all ? o.rows : o.rows.slice(0, 25)
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead><tr className="border-b border-slate-200 font-display text-slate-500">
          <th className="whitespace-nowrap py-2 pr-3">From row</th>
          {cols.map(c => <th key={c} className="whitespace-nowrap py-2 pr-3">{c}</th>)}
        </tr></thead>
        <tbody>
          {shown.map((r, i) => (
            <tr key={i} className="border-b border-slate-100 align-top">
              <td className="py-1.5 pr-3 text-slate-400">{o.sources[i].join(', ')}</td>
              {cols.map(c => {
                const issue = o.issues[i][c]
                return <td key={c} title={issue} className={`whitespace-nowrap py-1.5 pr-3 ${issue ? 'bg-amber-100 text-amber-900 ring-1 ring-inset ring-amber-300' : ''}`}>
                  {r[c] || (issue ? <i>blank</i> : '')}
                </td>
              })}
            </tr>))}
        </tbody>
      </table>
      {o.rows.length > 25 && (
        <button className="mt-3 font-display text-sm font-bold text-brand-600" onClick={() => setAll(!all)}>
          {all ? 'Show the first 25 rows' : `Show all ${o.rows.length} rows`}
        </button>
      )}
    </div>
  )
}
