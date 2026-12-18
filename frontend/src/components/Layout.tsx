// App shell around every page: navy sidebar (collapses to a slide-out menu on small screens),
// sticky top bar with the three global toggles (Environment / Entity / Run mode), warning banners
// for Live mode and the test environment, and the routed page itself via <Outlet>.
import {
  ArrowRightStartOnRectangleIcon, ArrowsRightLeftIcon, BeakerIcon, BriefcaseIcon, BuildingOffice2Icon, Cog6ToothIcon, DocumentDuplicateIcon,
  Bars3Icon, ExclamationTriangleIcon, HomeIcon, MagnifyingGlassIcon, MapPinIcon, PencilSquareIcon, QueueListIcon, SparklesIcon, UserCircleIcon,
  UserPlusIcon,
} from '@heroicons/react/24/outline'
import { useState, type ComponentType, type SVGProps } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { useMode } from '../mode'
import { LiveDialog } from './LiveDialog'
import { Segmented } from './ui'

type Icon = ComponentType<SVGProps<SVGSVGElement>>

/**
 * Cloudflare Access's sign-out address. Cloudflare answers it itself (it never reaches the Worker or the
 * app): it clears the Access sign-in cookie and shows a "You have been logged out" page. Visiting the app
 * again goes back through the Microsoft sign-in.
 */
const SIGN_OUT_URL = '/cdn-cgi/access/logout'

/** Sidebar menu, grouped by section ('' = no heading). Paths must match the routes in main.tsx. */
export const NAV: { section: string; items: { to: string; label: string; icon: Icon }[] }[] = [
  { section: '', items: [{ to: '/', label: 'Home', icon: HomeIcon }] },
  { section: 'Look up', items: [
    { to: '/search', label: 'Quick search', icon: MagnifyingGlassIcon },
    { to: '/dupe-check', label: 'Duplicate check', icon: DocumentDuplicateIcon },
    { to: '/addresses', label: 'Validate addresses', icon: MapPinIcon },
  ] },
  { section: 'Load', items: [
    { to: '/sanitize', label: 'Sanitize a sheet', icon: SparklesIcon },
    { to: '/load/companies', label: 'New companies', icon: BuildingOffice2Icon },
    { to: '/load/contacts', label: 'Contacts to companies', icon: UserPlusIcon },
    { to: '/load/positions', label: 'Positions', icon: BriefcaseIcon },
  ] },
  { section: 'Update', items: [
    { to: '/update/owners', label: 'Change owners', icon: ArrowsRightLeftIcon },
    { to: '/update/contacts', label: 'Contact status / type / source', icon: PencilSquareIcon },
  ] },
  { section: '', items: [
    { to: '/jobs', label: 'Job history', icon: QueueListIcon },
    { to: '/settings', label: 'Settings', icon: Cog6ToothIcon },
  ] },
]

/** Page frame used as the parent route for every page. */
export function Layout() {
  const { environment, setEnvironment, entity, setEntity, dryRun, setDryRun, meta } = useMode()
  const user = meta?.user  // null when run locally: no sign-in, so no Sign out button
  const [menu, setMenu] = useState(false)  // mobile sidebar open?

  // Switching to Live goes through a confirmation dialog first; switching back to Dry run is instant.
  // This only arms Live mode: each live run still asks for LIVE to be typed (see ToolPage / JobView).
  const [askLive, setAskLive] = useState(false)
  const toggleLive = (live: boolean) => live ? setAskLive(true) : setDryRun(true)

  return (
    <div className="flex min-h-screen">
      {/* dimmed backdrop behind the mobile menu; clicking it closes the menu */}
      {menu && <div className="fixed inset-0 z-30 bg-slate-900/40 backdrop-blur-sm lg:hidden" onClick={() => setMenu(false)} />}
      <aside className={`bg-navy-900 fixed inset-y-0 left-0 z-40 flex h-screen w-68 shrink-0 flex-col overflow-y-auto text-white transition-transform duration-300
        lg:sticky lg:top-0 lg:translate-x-0 ${menu ? 'translate-x-0 shadow-2xl' : '-translate-x-full'}`}>
        <div className="relative flex items-center gap-3 px-5 pt-6 pb-5">
          <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-white p-1.5"><img src="/logo.png" alt="Outsource logo" className="size-full object-contain" /></span>
          <div>
            <div className="font-display text-lg font-bold leading-tight">Outsource x Erecruit Hub</div>
            <div className="text-sm text-slate-400">Outsource API services</div>
          </div>
        </div>
        <nav className="relative flex-1 space-y-5 px-3 pb-6">
          {NAV.map((g, i) => (
            <div key={i} className="space-y-1">
              {g.section && <div className="px-3 pb-1 font-display text-[11px] font-bold uppercase tracking-[0.15em] text-slate-500">{g.section}</div>}
              {g.items.map(it => (
                // `end` on Home so "/" is not highlighted as active on every page
                <NavLink key={it.to} to={it.to} end={it.to === '/'} onClick={() => setMenu(false)}
                  className={({ isActive }) =>
                    `flex items-center gap-3 rounded-xl px-3 py-2 font-display text-[13.5px] font-bold transition ${
                      isActive ? 'bg-white/10 text-white' : 'text-slate-300 hover:bg-white/5 hover:text-white'}`}>
                  <it.icon className="size-5 shrink-0" />{it.label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
      </aside>

      <div className="min-w-0 flex-1">
        <header className="sticky top-0 z-20 border-b border-slate-200/70 bg-white/80 px-4 py-3 backdrop-blur-lg md:px-8">
          <div className="flex flex-wrap items-center justify-end gap-x-6 gap-y-2">
            <button className="mr-auto flex items-center gap-2 rounded-xl p-1.5 text-navy-900 hover:bg-slate-100 lg:hidden" onClick={() => setMenu(true)} aria-label="Open menu">
              <Bars3Icon className="size-6" /><img src="/logo.png" alt="" className="size-6 object-contain" /><span className="font-display font-bold text-navy-900">Erecruit Hub</span>
            </button>
            <Toggle label="Environment">
              <Segmented value={environment} onChange={setEnvironment}
                options={[{ value: 'production', label: 'Production' }, { value: 'test', label: 'Test (upgrade)' }]} />
            </Toggle>
            <Toggle label="Entity">
              <Segmented value={entity} onChange={setEntity}
                options={[{ value: 'outsource', label: 'Outsource' }, { value: 'crewforce', label: 'Crewforce' }]} />
            </Toggle>
            <Toggle label="Run mode">
              {/* `danger` paints the Live option red when it is selected */}
              <Segmented value={dryRun ? 'dry' : 'live'} onChange={v => toggleLive(v === 'live')} danger="live"
                options={[{ value: 'dry', label: 'Dry run' }, { value: 'live', label: 'Live' }]} />
            </Toggle>
            {user && (
              <div className="flex items-center gap-2 border-l border-slate-200 pl-4">
                <UserCircleIcon className="size-5 shrink-0 text-slate-400" />
                <span className="max-w-48 truncate font-display text-sm font-bold text-navy-900" title={user.email}>{user.name}</span>
                {/* A full page load, not a router link: the address is Cloudflare's, not one of the app's routes.
                    Jobs already running keep running on the server after sign-out. */}
                <a href={SIGN_OUT_URL}
                  className="flex items-center gap-1.5 rounded-lg px-2.5 py-1 font-display text-sm font-bold text-slate-500 hover:bg-slate-100 hover:text-navy-900">
                  <ArrowRightStartOnRectangleIcon className="size-4" />Sign out
                </a>
              </div>
            )}
          </div>
        </header>
        {/* Always-visible red banner while Live is on, so nobody forgets they are about to write. */}
        {!dryRun && (
          <div className="flex flex-wrap items-center gap-3 bg-rose-600 px-4 md:px-8 py-2.5 font-display text-sm font-bold text-white">
            <ExclamationTriangleIcon className="size-5" />
            LIVE mode: load and update tools will write to Erecruit ({entity}, {environment}).
            <button className="ml-auto rounded-lg bg-white/20 px-3 py-1 hover:bg-white/30" onClick={() => setDryRun(true)}>Back to dry run</button>
          </div>
        )}
        {environment === 'test' && (
          <div className="flex items-center gap-3 bg-amber-100 px-4 md:px-8 py-2 font-display text-sm font-bold text-amber-800">
            <BeakerIcon className="size-5" />
            Test environment (erecruitupgrade) - records here are not production data.
          </div>
        )}
        <main className="mx-auto max-w-7xl px-4 py-6 md:px-8 md:py-8"><Outlet /></main>
        {/* Confirm before switching the toggle to Live. No typing needed here: nothing runs yet. */}
        <LiveDialog onCancel={() => setAskLive(false)} onConfirm={() => { setAskLive(false); setDryRun(false) }}
          request={askLive ? {
            title: 'Switch to Live mode?', entity, environment, confirmLabel: 'Switch to Live',
            details: <>Load and update tools will change real records. Nothing runs yet: each live run still asks you to type LIVE.</>,
          } : null} />
      </div>
    </div>
  )
}

/** Small uppercase label next to one of the top-bar toggles. */
function Toggle({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2">
      <span className="font-display text-[11px] font-bold uppercase tracking-wider text-slate-400">{label}</span>
      {children}
    </div>
  )
}
