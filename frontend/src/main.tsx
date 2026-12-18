// App entry point: mounts React and declares every route.
// ModeProvider wraps everything so any page can read the global Environment / Entity / Dry-run toggles.
// All routes sit inside <Layout>, which draws the sidebar and top bar and renders the page in its <Outlet>.
// The route paths must match the `to` links in Layout's NAV and the TOOLS map in pages/other.tsx.
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { Layout } from './components/Layout'
import { ModeProvider } from './mode'
import { HomePage, JobPage, JobsPage, SearchPage, SettingsPage } from './pages/other'
import { SanitizePage } from './pages/sanitize'
import {
  DupeCheckPage, LoadCompaniesPage, LoadContactsPage, LoadPositionsPage, UpdateContactFieldsPage,
  UpdateOwnersPage, ValidateAddressesPage,
} from './pages/tools'
import './styles.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ModeProvider>
      <BrowserRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<HomePage />} />
            <Route path="search" element={<SearchPage />} />
            <Route path="dupe-check" element={<DupeCheckPage />} />
            <Route path="addresses" element={<ValidateAddressesPage />} />
            <Route path="sanitize" element={<SanitizePage />} />
            <Route path="load/companies" element={<LoadCompaniesPage />} />
            <Route path="load/contacts" element={<LoadContactsPage />} />
            <Route path="load/positions" element={<LoadPositionsPage />} />
            <Route path="update/owners" element={<UpdateOwnersPage />} />
            <Route path="update/contacts" element={<UpdateContactFieldsPage />} />
            <Route path="jobs" element={<JobsPage />} />
            <Route path="jobs/:id" element={<JobPage />} />
            <Route path="settings" element={<SettingsPage />} />
            {/* unknown URLs fall back to Home instead of a 404 page */}
            <Route path="*" element={<HomePage />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </ModeProvider>
  </StrictMode>,
)
