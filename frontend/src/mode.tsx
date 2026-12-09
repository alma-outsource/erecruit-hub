// Global behaviour toggles shown in the top bar and applied to every tool:
//   Environment  production | test (erecruitupgrade)
//   Entity       outsource | crewforce   (decides which API client - and so which entity - records land in)
//   Run mode     dry run (preview, nothing written) | live
// Persisted in localStorage except Live, which always resets to Dry run on reload.
// Also loads the backend's Meta (tool list + lookups) once, so every page can share it.
// Pages read all of this with useMode(); ToolPage merges the toggles into each job's params.
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, type Entity, type Environment, type Meta } from './api'

interface ModeState {
  environment: Environment
  entity: Entity
  dryRun: boolean
  setEnvironment: (e: Environment) => void
  setEntity: (e: Entity) => void
  setDryRun: (d: boolean) => void
  meta: Meta | null  // null while loading, or if the backend could not be reached
}

const ModeContext = createContext<ModeState | null>(null)

/** Read a saved choice, ignoring anything that is not an allowed value (stale or hand-edited storage). */
function stored<T extends string>(key: string, fallback: T, allowed: readonly T[]): T {
  const v = localStorage.getItem(key) as T | null
  return v && allowed.includes(v) ? v : fallback
}

/** Holds the global toggles and Meta; wrap the whole app in it (see main.tsx). */
export function ModeProvider({ children }: { children: ReactNode }) {
  const [environment, setEnvironment] = useState<Environment>(() =>
    stored('hub.environment', 'production', ['production', 'test'] as const))
  const [entity, setEntity] = useState<Entity>(() => stored('hub.entity', 'outsource', ['outsource', 'crewforce'] as const))
  // Safety: dry run is deliberately NOT saved, so every reload / new tab starts in Dry run.
  // Going live has to be a fresh, conscious choice each session.
  const [dryRun, setDryRun] = useState(true)
  const [meta, setMeta] = useState<Meta | null>(null)

  useEffect(() => { localStorage.setItem('hub.environment', environment) }, [environment])
  useEffect(() => { localStorage.setItem('hub.entity', entity) }, [entity])
  useEffect(() => { api.meta().then(setMeta).catch(() => setMeta(null)) }, [])
  // Expose the mode on <body data-mode / data-env> so CSS or devtools can see it without React.
  useEffect(() => {
    document.body.dataset.mode = dryRun ? 'dry' : 'live'
    document.body.dataset.env = environment
  }, [dryRun, environment])

  return (
    <ModeContext.Provider value={{ environment, entity, dryRun, setEnvironment, setEntity, setDryRun, meta }}>
      {children}
    </ModeContext.Provider>
  )
}

/** Current toggles + Meta. Throws if used outside ModeProvider, which would be a wiring mistake. */
export function useMode(): ModeState {
  const m = useContext(ModeContext)
  if (!m) throw new Error('useMode outside ModeProvider')
  return m
}
