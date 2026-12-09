// Shared building blocks used across pages: toggles, cards, headings, form fields, status badges,
// alerts, the file drop zone, the results table and time formatters. No data fetching here.
// Colours for verdicts / statuses all come from one place: toneOf() below.
import { ArrowUpTrayIcon, ChevronLeftIcon, ChevronRightIcon, DocumentTextIcon, FunnelIcon, XMarkIcon } from '@heroicons/react/24/outline'
import { useMemo, useRef, useState, type ReactNode } from 'react'
import type { Option } from '../api'

/** Pill-style single choice (radio group). `danger` names the option that turns red when selected (e.g. Live). */
export function Segmented<T extends string>({ value, onChange, options, danger }: {
  value: T; onChange: (v: T) => void; options: { value: T; label: string }[]; danger?: T
}) {
  return (
    <div className="inline-flex flex-wrap gap-1 rounded-xl bg-slate-100 p-1 ring-1 ring-slate-200/70" role="radiogroup">
      {options.map(o => {
        const on = value === o.value
        const tone = !on ? 'text-slate-500 hover:bg-white/70 hover:text-slate-800'
          : danger === o.value ? 'bg-rose-600 text-white shadow-sm'
          : 'bg-white text-navy-900 shadow-sm ring-1 ring-slate-200'
        return (
          <button key={o.value} type="button" role="radio" aria-checked={on}
            className={`rounded-lg px-3 py-1.5 font-display text-[13px] font-bold transition ${tone}`}
            onClick={() => onChange(o.value)}>{o.label}</button>
        )
      })}
    </div>
  )
}

/** White rounded panel with an optional title row and action buttons on the right. */
export function Card({ title, actions, children, className = '' }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string
}) {
  return (
    <section className={`relative overflow-hidden rounded-2xl bg-white p-6 shadow-sm ring-1 ring-slate-200/80 ${className}`}>
      {(title || actions) && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <h2 className="flex items-center gap-2 text-lg">{title}</h2>
          <div className="flex flex-wrap items-center gap-2">{actions}</div>
        </div>
      )}
      {children}
    </section>
  )
}

/** Numbered step heading: a navy number tile + title. */
export function Step({ n, children }: { n: number; children: ReactNode }) {
  return (
    <span className="flex items-center gap-3">
      <span className="grid size-7 place-items-center rounded-lg bg-navy-900 font-display text-sm font-bold text-white">{n}</span>
      {children}
    </span>
  )
}

/** Page title (h1) with an optional pill beside it and an intro paragraph below. */
export function PageHead({ title, pill, actions, children }: {
  title: ReactNode; pill?: ReactNode; actions?: ReactNode; children?: ReactNode
}) {
  return (
    <div className="mb-8">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-3xl font-bold md:text-4xl">{title}</h1>
        {pill}
        {/* top-right buttons, e.g. "Download template" */}
        {actions && <div className="ml-auto flex flex-wrap gap-2">{actions}</div>}
      </div>
      {children && <p className="mt-3 max-w-3xl text-[17px] text-slate-600">{children}</p>}
    </div>
  )
}

/** Says what a page will do right now: read-only tool, dry-run preview, or LIVE (red). */
export function ModePill({ mode }: { mode: 'ro' | 'dry' | 'live' }) {
  const cls = {
    ro: 'bg-sky-100 text-sky-700 ring-sky-200',
    dry: 'bg-leaf-100 text-leaf-800 ring-leaf-200',
    live: 'bg-rose-600 text-white ring-rose-600',
  }[mode]
  const text = { ro: 'Read-only', dry: 'Dry run - preview only', live: 'LIVE - will write' }[mode]
  return <span className={`rounded-full px-3 py-1 font-display text-xs font-bold ring-1 ${cls}`}>{text}</span>
}

/** Labelled form field. Wrapped in <label> so clicking the label focuses the input inside. */
export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="block space-y-1.5">
      <span className="block font-display text-[13px] font-bold text-slate-700">{label}</span>
      <div className="space-y-2">{children}</div>
      {hint && <span className="block text-sm text-slate-500">{hint}</span>}
    </label>
  )
}

/** Checkbox with label and an optional grey hint after it. */
export function Check({ label, checked, onChange, hint }: {
  label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string
}) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 py-0.5">
      <input type="checkbox" className="mt-1" checked={checked} onChange={e => onChange(e.target.checked)} />
      <span>{label}{hint && <span className="text-slate-500"> - {hint}</span>}</span>
    </label>
  )
}

/**
 * Dropdown of Erecruit lookup values. The value is the numeric ID; '' means "not chosen"
 * (the first, placeholder option), which the backend reads as "use the default / leave as is".
 */
export function IdSelect({ value, onChange, options, placeholder = 'Default' }: {
  value: number | ''; onChange: (v: number | '') => void; options: Option[]; placeholder?: string
}) {
  return (
    <select value={value} onChange={e => onChange(e.target.value === '' ? '' : Number(e.target.value))}>
      <option value="">{placeholder}</option>
      {options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  )
}

/** Colour family for a status/verdict: good = green, bad = red, warn = amber, info = blue, plain = grey. */
export type Tone = 'good' | 'bad' | 'warn' | 'info' | 'plain'

/**
 * Pick a colour from the FIRST WORD of a value. Backend verdicts look like "NEW", "EXISTS (id 123)" or
 * "NOT SENT: missing owner", so the first word (cut at space, colon or bracket) carries the meaning
 * and the rest is detail. Unknown words are 'plain'. Add new backend verdict words to these lists.
 * Note: 'NOT' and 'FALSE' are red (e.g. NOT SENT, address Valid = FALSE); WOULD (dry-run "would create")
 * and REUSED are amber - they are worth a glance but not errors (see Outcome in JobView).
 */
export function toneOf(value: unknown): Tone {
  const k =String(value ?? '').split(/[ :(]/)[0].toUpperCase()
  return ['OK', 'NEW', 'UPDATED', 'SUCCEEDED', 'TRUE', 'ALREADY'].includes(k) ? 'good'
    : ['EXISTS', 'FAILED', 'ERROR', 'STOPPED', 'FALSE', 'NOT', 'EXPIRED'].includes(k) ? 'bad'
    : ['REVIEW', 'SKIPPED', 'PARTIAL', 'WOULD', 'CHECK', 'INCOMPLETE', 'UNRESOLVED', 'CANCELLED', 'REUSED'].includes(k) ? 'warn'
    : ['RUNNING', 'QUEUED'].includes(k) ? 'info' : 'plain'
}

// Tailwind classes per tone. Written out in full (not built from strings) so Tailwind's scanner finds them.
const BADGE: Record<Tone, string> = {
  good: 'bg-leaf-100 text-leaf-800 ring-leaf-300/60',
  bad: 'bg-rose-100 text-rose-700 ring-rose-300/60',
  warn: 'bg-amber-100 text-amber-800 ring-amber-300/60',
  info: 'bg-brand-100 text-brand-700 ring-brand-300/60',
  plain: 'bg-slate-100 text-slate-600 ring-slate-300/60',
}
// The 'info' dot pulses: info = running / queued.
const DOT: Record<Tone, string> = {
  good: 'bg-leaf-500', bad: 'bg-rose-500', warn: 'bg-amber-500', info: 'bg-brand-500 animate-pulse', plain: 'bg-slate-400',
}

/** Coloured pill for a status or verdict; colour chosen by toneOf(). */
export function Badge({ value }: { value: unknown }) {
  const s = String(value ?? '')
  const tone = toneOf(s)
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 font-display text-[11.5px] font-bold ring-1 ${BADGE[tone]}`}>
      <span className={`size-1.5 rounded-full ${DOT[tone]}`} />{s}
    </span>
  )
}

const ALERT: Record<Tone, string> = {
  good: 'bg-leaf-50 text-leaf-800 ring-leaf-200',
  bad: 'bg-rose-50 text-rose-700 ring-rose-200',
  warn: 'bg-amber-50 text-amber-800 ring-amber-200',
  info: 'bg-brand-50 text-brand-800 ring-brand-200',
  plain: 'bg-slate-50 text-slate-700 ring-slate-200',
}

/** Coloured message box (errors, notes, warnings). */
export function Alert({ tone = 'info', children }: { tone?: Tone; children: ReactNode }) {
  return <div className={`my-3 rounded-xl px-4 py-3 text-[15px] ring-1 ${ALERT[tone]}`}>{children}</div>
}

/**
 * Drag-and-drop / click-to-choose zone for one file, backed by a hidden <input type="file">.
 * Shows the chosen file with a remove button; `accept` only filters the picker, it is not a validation.
 */
export function FileDrop({ file, onFile, accept = '.xlsx,.xlsm,.csv', label = 'Drop a spreadsheet here or click to choose' }: {
  file: File | null; onFile: (f: File | null) => void; accept?: string; label?: string
}) {
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const state = file ? 'border-leaf-400 bg-leaf-50/60'
    : over ? 'border-brand-500 bg-brand-50 scale-[1.01]' : 'border-slate-300 bg-slate-50/60 hover:border-brand-400 hover:bg-brand-50/40'
  return (
    // preventDefault on dragover/drop stops the browser from opening the dropped file itself
    <div className={`group cursor-pointer rounded-2xl border-2 border-dashed p-6 text-center transition ${state}`}
      onClick={() => input.current?.click()}
      onDragOver={e => { e.preventDefault(); setOver(true) }}
      onDragLeave={() => setOver(false)}
      onDrop={e => { e.preventDefault(); setOver(false); onFile(e.dataTransfer.files[0] ?? null) }}>
      <input ref={input} type="file" accept={accept} hidden onChange={e => onFile(e.target.files?.[0] ?? null)} />
      {file ? (
        <div className="flex items-center justify-center gap-3">
          <span className="grid size-10 place-items-center rounded-xl bg-leaf-600 text-white"><DocumentTextIcon className="size-5" /></span>
          <div className="text-left">
            <div className="font-display font-bold text-slate-800">{file.name}</div>
            <div className="text-sm text-slate-500">{(file.size / 1024).toFixed(0)} KB</div>
          </div>
          {/* stopPropagation so removing the file doesn't also open the file picker */}
          <button type="button" title="Remove" className="ml-2 rounded-lg p-1.5 text-slate-400 hover:bg-rose-100 hover:text-rose-600"
            onClick={e => { e.stopPropagation(); onFile(null) }}><XMarkIcon className="size-5" /></button>
        </div>
      ) : (
        <div className="space-y-2">
          <span className="mx-auto grid size-12 place-items-center rounded-2xl bg-brand-50 text-brand-600 transition group-hover:bg-brand-100">
            <ArrowUpTrayIcon className="size-6" />
          </span>
          <div className="font-display font-bold text-slate-700">{label}</div>
          <div className="text-xs tracking-wide text-slate-400">{accept.replaceAll(',', '  ')}</div>
        </div>
      )}
    </div>
  )
}

/** Dashed placeholder for "nothing here yet". */
export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-xl border border-dashed border-slate-200 py-10 text-center text-slate-400">{children}</div>
}

/**
 * Column names that hold a per-row verdict in tool output. Those cells are drawn as badges, and the first
 * one found drives the filter chips here and the Outcome line in JobView. ('Company' is the company-level
 * verdict column in loader output; 'Valid' is TRUE/FALSE from address validation.)
 */
export const VERDICT_KEYS = ['Verdict', 'Result', 'Valid', 'Company']

/**
 * The verdict column of a result table, picked in VERDICT_KEYS priority order - NOT column order. The
 * duplicate check has both "Company" (a company name) and "Verdict"; taking the first column that matched
 * used to pick "Company", so company names became badges and the Outcome line counted names.
 */
export function verdictColumn(columns: string[], keys: string[] = VERDICT_KEYS): string | undefined {
  return keys.find(k => columns.includes(k))
}

/**
 * Client-side results table: text filter, verdict filter chips, click-to-sort headers and paging.
 * All rows are already in memory; paging only limits how many are drawn at once.
 * Pass verdictKeys={[]} for plain data (e.g. a file preview) so nothing becomes a badge.
 */
export function DataTable({ columns, rows, verdictKeys = VERDICT_KEYS, pageSize = 50 }: {
  columns: string[]; rows: Record<string, unknown>[]; verdictKeys?: string[]; pageSize?: number
}) {
  const [q, setQ] = useState('')
  const [sort, setSort] = useState<{ col: string; dir: 1 | -1 } | null>(null)
  const [page, setPage] = useState(0)
  const [only, setOnly] = useState('')  // selected verdict chip ('' = all)
  const verdictCol = verdictColumn(columns, verdictKeys)
  // distinct verdict values, for the filter chips
  const verdicts = useMemo(() => verdictCol
    ? [...new Set(rows.map(r => String(r[verdictCol] ?? '')).filter(Boolean))].sort() : [], [rows, verdictCol])

  // verdict chip -> text filter (any column) -> sort. Memoised because results can be thousands of rows.
  const shown = useMemo(() => {
    let out = rows
    if (only && verdictCol) out = out.filter(r => String(r[verdictCol] ?? '') === only)
    if (q) {
      const needle = q.toLowerCase()
      out = out.filter(r => columns.some(c => String(r[c] ?? '').toLowerCase().includes(needle)))
    }
    if (sort) {
      out = [...out].sort((a, b) => {  // copy first: never sort the caller's array in place
        const x = a[sort.col] ?? '', y = b[sort.col] ?? ''
        // numbers compare as numbers; text uses numeric-aware compare so "10" sorts after "9"
        const n = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true })
        return n * sort.dir
      })
    }
    return out
  }, [rows, q, sort, only, verdictCol, columns])
  const pages = Math.max(1, Math.ceil(shown.length / pageSize))
  const slice = shown.slice(page * pageSize, page * pageSize + pageSize)

  if (!rows.length) return <Empty>No rows yet.</Empty>
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <div className="relative w-64">
          <FunnelIcon className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-slate-400" />
          <input className="pl-9" placeholder="Filter rows..." value={q} onChange={e => { setQ(e.target.value); setPage(0) }} />
        </div>
        {/* chips only help when there is more than one verdict to choose between */}
        {verdicts.length > 1 && (
          <div className="flex flex-wrap gap-1.5">
            <Chip on={!only} onClick={() => { setOnly(''); setPage(0) }}>All ({rows.length})</Chip>
            {verdicts.map(v => (
              <Chip key={v} on={only === v} tone={toneOf(v)} onClick={() => { setOnly(only === v ? '' : v); setPage(0) }}>
                {v} ({rows.filter(r => String(r[verdictCol!]) === v).length})
              </Chip>
            ))}
          </div>
        )}
        <span className="ml-auto text-sm text-slate-500">{shown.length} of {rows.length} rows</span>
      </div>
      <div className="max-h-[560px] overflow-auto rounded-xl ring-1 ring-slate-200">
        <table className="min-w-full text-sm">
          <thead className="sticky top-0 z-10">
            <tr>{columns.map(c => (
              // click a header: sort ascending; click it again to flip direction
              <th key={c} className="cursor-pointer whitespace-nowrap bg-brand-50 px-3 py-2.5 text-left text-xs font-bold text-brand-800 select-none hover:bg-brand-100"
                onClick={() => setSort(s => s?.col === c ? { col: c, dir: s.dir === 1 ? -1 : 1 } : { col: c, dir: 1 })}>
                {c}{sort?.col === c ? (sort.dir === 1 ? ' ▲' : ' ▼') : ''}
              </th>))}</tr>
          </thead>
          <tbody className="divide-y divide-slate-100">{slice.map((r, i) => (
            <tr key={i} className="odd:bg-white even:bg-slate-50/60 hover:bg-brand-50/50">{columns.map(c => (
              <td key={c} className="max-w-xs truncate px-3 py-2" title={String(r[c] ?? '')}>
                {c === verdictCol && r[c] !== undefined && r[c] !== '' ? <Badge value={r[c]} /> : String(r[c] ?? '')}
              </td>))}</tr>))}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="mt-3 flex items-center justify-end gap-2 text-sm">
          <button className="btn px-2.5 py-1.5" disabled={page === 0} onClick={() => setPage(p => p - 1)}><ChevronLeftIcon className="size-4" />Prev</button>
          <span className="px-2 font-display font-bold text-slate-600">Page {page + 1} / {pages}</span>
          <button className="btn px-2.5 py-1.5" disabled={page >= pages - 1} onClick={() => setPage(p => p + 1)}>Next<ChevronRightIcon className="size-4" /></button>
        </div>
      )}
    </div>
  )
}

/** Verdict filter button; dark when selected, otherwise tinted like the verdict's badge. */
function Chip({ on, tone = 'plain', onClick, children }: { on: boolean; tone?: Tone; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick}
      className={`rounded-full px-3 py-1 font-display text-xs font-bold ring-1 transition ${
        on ? 'bg-slate-800 text-white ring-slate-800' : `${BADGE[tone]} hover:brightness-95`}`}>
      {children}
    </button>
  )
}

/** Unix seconds (as the backend sends) -> local date/time text; '' for null. */
export function fmtTime(ts: number | null) {
  return ts ? new Date(ts * 1000).toLocaleString() : ''
}

/** Duration: "4.2s" under a minute, otherwise "3m 12s". */
export function fmtSecs(s: number) {
  return s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`
}
