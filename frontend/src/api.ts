// Typed access to the Python API. Every page goes through here.
//
// This is the only file that knows backend URLs (all under /api). In dev, Vite proxies /api to the
// Python server (see vite.config.ts); in production the Python server serves this app itself, so
// relative URLs work in both cases. The types below mirror the JSON the backend returns.

/** Which Erecruit site: live production or the "erecruitupgrade" test site. */
export type Environment = 'production' | 'test'
/** Which company's Erecruit data (each has its own API client, so records land in that entity). */
export type Entity = 'outsource' | 'crewforce'

/** One tool as described by the backend (/api/meta). */
export interface ToolInfo {
  name: string
  title: string
  description: string
  writes: boolean   // false = read-only tool; the UI hides Live controls for it
  replaces: string  // the old script(s) this tool replaces, shown on the home page
}

/** An Erecruit lookup value (source, tag, status...): display label + numeric ID sent to the API. */
export interface Option { label: string; value: number }

/** App-wide reference data loaded once at startup: tool list plus dropdown lookups. */
export interface Meta {
  /** Signed-in person on the hosted (Cloudflare Access) app; null when run locally, where there is no sign-in. */
  user: { name: string; email: string } | null
  tools: ToolInfo[]
  environments: Environment[]
  entities: Entity[]
  lookups: {
    owners: string[]
    contact_types: Option[]
    sources: Option[]
    industries: Option[]
    tags: Option[]
    contact_statuses: Option[]
  }
}

/** State of one WebAPI token. `source` is null when there is no token; times are Unix seconds. */
export interface TokenInfo { source: string | null; expires_at: number | null; expires_in: number | null }
/**
 * Which connections are configured. The backend never returns secret values, only whether they are set:
 * WebAPI entries (keyed "environment:entity") are objects, the others (quicksearch, google) are booleans.
 */
export interface Status {
  credentials: Record<string, { host: string; client_credentials: boolean; env_token: boolean } | boolean>
  tokens: Record<string, TokenInfo>  // keyed "environment:entity", e.g. "production:outsource"
}

export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
/** One job log line; `seq` is unique per job and used as the React key. */
export interface LogLine { seq: number; ts: number; level: 'info' | 'warn' | 'error'; msg: string }
/** A background run of a tool. Times are Unix seconds; `params` include the global toggles (dry_run, entity...). */
export interface Job {
  id: string
  tool: string
  title: string
  params: Record<string, unknown>
  status: JobStatus
  created: number
  started: number | null
  finished: number | null
  elapsed: number
  done: number
  total: number
  stage: string
  summary: Record<string, unknown>
  error: string
  columns: string[]
  rows?: Record<string, unknown>[]  // only in the full job response, not in list / event payloads
  row_count: number
  artifacts: string[]   // output file names, downloadable via api.fileUrl
  input_name: string
  run_by: string        // signed-in name on the hosted app, Windows user locally, '' for old jobs
  run_by_email: string  // their sign-in email (hosted app only)
  cancelled_by: string
}

/** Quick look at an uploaded spreadsheet before running: sheets, headers and the first few rows. */
export interface Inspection {
  name: string
  sheets: string[]
  sheet?: string
  headers: string[]
  rows: Record<string, unknown>[]
  row_count: number | null
  suggested_tool?: string | null  // backend's guess at which tool this file is for
  note?: string                   // replaces the row/column summary for files that aren't plain tables (e.g. PDFs)
}

/** Sanitize step 1: the sheet's columns, a few sample values each, and the suggested meaning of each column. */
export interface SanitizeAnalysis {
  name: string
  sheets: string[]
  sheet: string
  headers: string[]
  header_row: number                 // spreadsheet row the headers were found on (title rows above are skipped)
  row_count: number
  samples: Record<string, { values: string[]; filled: number }>
  mapping: Record<string, string>    // header -> field key, '' = ignore
  fields: { key: string; label: string; group: string }[]
  suggested_tool: string | null
  supported_tools: string[]
}

/** One Erecruit company record (a branch) found by QuickSearch. */
export interface SanitizeBranch { id: string; name: string; entity: string; city: string; state: string; status: string; owner: string }

/** Every record found for one company on the sheet. `search` is the term used (the sheet's name or a "search again" one). */
export interface SanitizeCompany { company: string; search: string; entity: string; error: string; hits: SanitizeBranch[] }

/**
 * One office (company + city + state) and where its contacts go. decision: a Company ID (existing branch),
 * 'new' (create a branch) or '' (a person must choose). auto is what the server would pick on its own.
 */
export interface SanitizeOffice {
  key: string; company: string; company_key: string; city: string; state: string; rows: number[]
  auto: string; reason: string; decision: string; candidates: SanitizeBranch[]; other_entities: SanitizeBranch[]
}

/** One cleaned output file: rows in the tool's template layout, with problems per cell. */
export interface SanitizeOutput {
  tool: string
  title: string
  columns: string[]
  rows: Record<string, string>[]
  sources: number[][]                // source spreadsheet rows behind each output row
  issues: Record<string, string>[]   // per output row: column -> problem
  problem_count: number
}

export interface SanitizePreview {
  records: number; notes: { rows: number[]; message: string }[]; outputs: SanitizeOutput[]; offices: SanitizeOffice[]
}

/** The Sanitize choices every step after the mapping re-sends with the file. */
export interface SanitizeChoices {
  sheet: string
  mapping: Record<string, string>
  defaultOwner: string
  branches: Record<string, SanitizeCompany>  // company key -> records found (empty until the check runs)
  decisions: Record<string, string>          // office key -> Company ID or 'new', where the person chose
}

function sanitizeForm(file: File, c: Partial<SanitizeChoices>, extra: Record<string, string> = {}) {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('sheet', c.sheet ?? '')
  if (c.mapping) fd.append('mapping', JSON.stringify(c.mapping))
  if (c.defaultOwner) fd.append('default_owner', c.defaultOwner)
  if (c.branches) fd.append('branches', JSON.stringify(c.branches))
  if (c.decisions) fd.append('decisions', JSON.stringify(c.decisions))
  for (const [k, v] of Object.entries(extra)) fd.append(k, v)
  return { method: 'POST', body: fd }
}

/** One Quick search result. */
export interface SearchHit {
  entity: string; type: string; id: string; name: string; detail: string; status: string
  owner: string; phone: string; email: string; city: string; state: string
}

/**
 * fetch + JSON with readable errors. On a non-2xx reply it throws an Error whose message is the
 * server's `detail` (FastAPI-style error body) when there is one, so pages can show it as-is.
 */
async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init)
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const body = await r.json()
      msg = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body)
    } catch { /* not JSON */ }
    throw new Error(msg)
  }
  return r.json() as Promise<T>
}

/** RequestInit for a JSON POST. */
const json = (body: unknown): RequestInit => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

/** All backend calls. The job log is not here: JobView opens its event stream (/api/jobs/:id/events) directly. */
export const api = {
  meta: () => request<Meta>('/api/meta'),
  status: () => request<Status>('/api/status'),
  // A pasted token is kept in server memory only (until restart), never written to disk.
  setToken: (environment: Environment, entity: Entity, token: string) =>
    request<TokenInfo>('/api/auth/token', json({ environment, entity, token })),
  clearToken: (environment: Environment, entity: Entity) =>
    request(`/api/auth/token?environment=${environment}&entity=${entity}`, { method: 'DELETE' }),
  search: (q: string, entities: string[], environment: Environment) =>
    request<{ term: string; count: number; results: SearchHit[] }>(
      `/api/search?q=${encodeURIComponent(q)}&entities=${entities.join(',')}&environment=${environment}`),
  // Files go up as multipart form data; an empty sheet means "let the server pick".
  inspect: (file: File, sheet = '') => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('sheet', sheet)
    return request<Inspection>('/api/files/inspect', { method: 'POST', body: fd })
  },
  // Starts a background job and returns at once. `params` travel as one JSON string in the form
  // (multipart can't nest objects); they already include dry_run / confirm_live from ToolPage.
  startJob: (tool: string, file: File, params: Record<string, unknown>) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('params', JSON.stringify(params))
    return request<Job>(`/api/tools/${tool}/jobs`, { method: 'POST', body: fd })
  },
  jobs: (tool = '') => request<Job[]>(`/api/jobs${tool ? `?tool=${tool}` : ''}`),
  job: (id: string) => request<Job>(`/api/jobs/${id}`),
  cancel: (id: string) => request<Job>(`/api/jobs/${id}/cancel`, { method: 'POST' }),
  // Re-runs a past job with the same file and options. A live rerun must send confirm_live: true,
  // which the server checks too, so a buggy or forged request can't write by accident.
  // limit: 1 is the "only the first record" option from LiveDialog.
  rerun: (id: string, body: { dry_run: boolean; confirm_live?: boolean; limit?: number }) =>
    request<Job>(`/api/jobs/${id}/rerun`, json(body)),
  // A URL, not a fetch: used as an <a download> href for job output files.
  fileUrl: (id: string, name: string) => `/api/jobs/${id}/files/${encodeURIComponent(name)}`,
  jobLogUrl: '/api/jobs/log.xlsx',
  templateUrl: (tool: string) => `/api/tools/${encodeURIComponent(tool)}/template`,
  // Sanitize page. Every call re-sends the file; the server keeps nothing between steps.
  sanitizeAnalyze: (file: File, sheet = '') =>
    request<SanitizeAnalysis>('/api/sanitize/analyze', sanitizeForm(file, { sheet })),
  // searchNames: company key -> another name to search for it ("DPR" -> "DPR Construction").
  sanitizeBranches: (file: File, c: SanitizeChoices, environment: Environment, entity: Entity, searchNames: Record<string, string>) =>
    request<{ companies: Record<string, SanitizeCompany> }>('/api/sanitize/branches',
      sanitizeForm(file, { sheet: c.sheet, mapping: c.mapping }, { environment, entity, search_names: JSON.stringify(searchNames) })),
  sanitizePreview: (file: File, c: SanitizeChoices) =>
    request<SanitizePreview>('/api/sanitize/preview', sanitizeForm(file, c)),
  // The cleaned xlsx for one tool, as a File ready to download or to hand to that tool's page.
  sanitizeBuild: async (file: File, c: SanitizeChoices, tool: string): Promise<File> => {
    const r = await fetch('/api/sanitize/build', sanitizeForm(file, c, { tool }))
    if (!r.ok) {
      let msg = `${r.status} ${r.statusText}`
      try { msg = (await r.json()).detail ?? msg } catch { /* not JSON */ }
      throw new Error(msg)
    }
    const name = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') ?? '')?.[1] ?? `${tool}_clean.xlsx`
    return new File([await r.blob()], name, { type: r.headers.get('content-type') ?? '' })
  },
}
