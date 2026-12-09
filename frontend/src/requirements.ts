// Which connections a run needs, so the page can say so before Run instead of failing after it.
// Mirrors the backend: loaders need a token only when live (dry runs record writes), but the
// owner / contact-field updates read every record first, so they need one even for a dry run.
// Keep this in step with the backend when a tool's needs change; it is only a warning, the server
// still fails the run if a connection is really missing.
import type { Status } from './api'

/** One missing connection: what it is (`label`) and how to set it up (`fix`). */
export interface Missing { key: string; label: string; fix: string }

/**
 * List the connections this run would need but which are not set up.
 * `live` should already be false for read-only tools (ToolPage passes `writes && !dryRun`).
 */
export function missingConnections(tool: string, params: Record<string, unknown>, opts: {
  live: boolean; environment: string; entity: string; status: Status | null
}): Missing[] {
  const { live, environment, entity, status } = opts
  if (!status) return []                       // unknown yet - don't warn on a guess
  const c = status.credentials
  const tokenOk = !!status.tokens[`${environment}:${entity}`]?.source
  const out: Missing[] = []
  // Small helpers: each adds a warning only if that connection is missing (`a || push()` short-circuits).
  const token = () => tokenOk || out.push({
    key: 'token', label: `WebAPI token for ${entity} / ${environment}`,
    fix: environment === 'test' ? 'ERECRUIT_TEST_CLIENT_ID / _SECRET in .env, or paste a token' : 'client ID / secret in .env, or paste a token',
  })
  const qs = () => c['quicksearch'] || out.push({ key: 'quicksearch', label: 'QuickSearch login', fix: 'ERECRUIT_USER / ERECRUIT_PASS in .env' })

  switch (tool) {
    case 'load-companies':
    case 'load-contacts':
      if (live) token()
      if (params.precheck) qs()   // the duplicate precheck uses QuickSearch, even in a dry run
      break
    case 'load-positions':
      if (live) token()
      break
    case 'update-owners':
    case 'update-contact-fields':
      token()   // always: these read each record before deciding what to change
      break
    case 'dupe-check':
      // 'sql-only' and 'export' work offline from files, so they need nothing
      if (params.method === 'quicksearch') qs()
      if (params.method === 'sql' && !c['sql']) out.push({ key: 'sql', label: 'SQL database', fix: 'ERECRUIT_SQL_SERVER / ERECRUIT_SQL_DB in .env' })
      break
    case 'validate-addresses':
      if (!c['google']) out.push({ key: 'google', label: 'Google address key', fix: 'GOOGLE_MAPS_API_KEY in .env' })
      break
  }
  return out
}
