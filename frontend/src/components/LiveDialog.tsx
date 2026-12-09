// The confirmation modal for anything that writes to Erecruit. Used in three places:
//   - Layout: switching the Run mode toggle to Live (one click, no typing)
//   - ToolPage: starting a live run (type LIVE, optional "only the first record")
//   - JobView: re-running a successful dry run live (same as ToolPage)
// The parent decides when it is open by passing a `request`; null = closed.
import { ExclamationTriangleIcon } from '@heroicons/react/24/outline'
import { useEffect, useRef, useState, type ReactNode } from 'react'

/** What the dialog should show and ask for. */
export interface LiveRequest {
  title: string
  entity: string
  environment: string
  /** What will happen, e.g. counts from the dry run. */
  details?: ReactNode
  /** Ask the user to type LIVE (runs). Switching the toggle only needs a click. */
  requireTyping?: boolean
  /** Offer "only the first record" (sends limit=1). */
  allowFirstOnly?: boolean
  /** Text on the red button; defaults to "Run LIVE" / "Run 1 record LIVE". */
  confirmLabel?: string
}

/**
 * Replaces the browser's confirm()/prompt() for anything that writes to Erecruit:
 * says where and how much, and for runs asks for LIVE to be typed.
 */
export function LiveDialog({ request, onConfirm, onCancel }: {
  request: LiveRequest | null
  onConfirm: (opts: { limit?: number }) => void
  onCancel: () => void
}) {
  const [typed, setTyped] = useState('')
  const [firstOnly, setFirstOnly] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  // Keep the latest onCancel in a ref so the Escape listener below can call it without
  // re-subscribing every render (parents pass a new arrow function each time).
  const cancel = useRef(onCancel)
  cancel.current = onCancel

  const open = request != null
  // Each time the dialog opens: clear the previous answer (a typed LIVE must never carry over),
  // focus the LIVE box, and let Escape cancel.
  useEffect(() => {
    if (!open) return
    setTyped('')
    setFirstOnly(false)
    setTimeout(() => input.current?.focus(), 0)  // wait one tick: the input only exists after this render
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') cancel.current() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  if (!request) return null
  // Confirm stays disabled until LIVE is typed (case and surrounding spaces ignored), when typing is required.
  const ok =!request.requireTyping || typed.trim().toUpperCase() === 'LIVE'
  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    // limit 1 = "only the first record": a safe first live test before running the whole file
    if (ok) onConfirm({ limit: firstOnly ? 1 : undefined })
  }

  return (
    // Clicking the backdrop cancels; clicks inside the form are stopped so they don't reach it.
    <div className="fixed inset-0 z-50 grid place-items-center bg-navy-900/50 p-4" onClick={onCancel}>
      <form role="dialog" aria-modal="true" aria-labelledby="live-title" onSubmit={submit} onClick={e => e.stopPropagation()}
        className="w-full max-w-lg overflow-hidden rounded-2xl bg-white shadow-2xl ring-1 ring-slate-200">
        <div className="flex items-start gap-3 border-b border-rose-100 bg-rose-50 px-6 py-4">
          <ExclamationTriangleIcon className="mt-0.5 size-6 shrink-0 text-rose-600" />
          <div>
            <h2 id="live-title" className="text-lg">{request.title}</h2>
            <p className="text-sm text-rose-700">
              This writes to Erecruit: <b className="capitalize">{request.entity}</b> / <b className="capitalize">{request.environment}</b>
            </p>
          </div>
        </div>
        <div className="space-y-4 px-6 py-5">
          {request.details && <div className="text-[15px] text-slate-700">{request.details}</div>}
          {request.allowFirstOnly && (
            <label className="flex cursor-pointer items-start gap-2.5 rounded-xl bg-slate-50 p-3 ring-1 ring-slate-200">
              <input type="checkbox" className="mt-1" checked={firstOnly} onChange={e => setFirstOnly(e.target.checked)} />
              <span><b className="font-display">Only the first record</b>
                <span className="block text-sm text-slate-500">Recommended for a first test: run one record, check it in Erecruit, then run the rest.</span></span>
            </label>
          )}
          {request.requireTyping && (
            <label className="block space-y-1.5">
              <span className="block font-display text-[13px] font-bold text-slate-700">Type LIVE to confirm</span>
              <input ref={input} value={typed} onChange={e => setTyped(e.target.value)} placeholder="LIVE" autoComplete="off" />
            </label>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t border-slate-100 bg-slate-50 px-6 py-4">
          <button type="button" className="btn" onClick={onCancel}>Cancel</button>
          <button type="submit" className="btn-danger" disabled={!ok}>
            {request.confirmLabel ?? (firstOnly ? 'Run 1 record LIVE' : 'Run LIVE')}
          </button>
        </div>
      </form>
    </div>
  )
}
