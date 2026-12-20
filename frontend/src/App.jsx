import { Suspense, lazy } from 'react'
import { HashRouter, Route, Routes, Navigate } from 'react-router-dom'
import { StillProvider, ClockProvider } from './hooks/ui.jsx'
import { ShellDataProvider, UIProvider, useShellData } from './state/ShellData.jsx'
import { AppShell } from './components/AppShell.jsx'

// Pages load lazily, so one page that fails to load (or is half-saved in development) never takes the shell or the other pages down.
const Overview = lazy(() => import('./pages/Overview/index.jsx'))
const Today = lazy(() => import('./pages/Today/index.jsx'))
const NeedsYou = lazy(() => import('./pages/NeedsYou/index.jsx'))
const Decisions = lazy(() => import('./pages/Decisions/index.jsx'))
const Readiness = lazy(() => import('./pages/Readiness/index.jsx'))
const Hold = lazy(() => import('./pages/Hold/index.jsx'))
const Hunting = lazy(() => import('./pages/Hunting/index.jsx'))
const Crypto = lazy(() => import('./pages/Crypto/index.jsx'))
const Reports = lazy(() => import('./pages/Reports/index.jsx'))
const System = lazy(() => import('./pages/System/index.jsx'))
const Kit = lazy(() => import('./pages/Kit/index.jsx'))
const page = (el) => <Suspense fallback={<div className="page-loading" aria-busy="true" />}>{el}</Suspense>

// Each route points at src/pages/<Name>/index.jsx.
// #/kit is a hidden reference page that renders every shared component in all its states (not in the navigation).
function Clocked({ children }) {
  const { overview, fixtureMode } = useShellData()
  // fixtures: clock starts at the snapshot time so session states match the data; live: real time
  return <ClockProvider anchor={fixtureMode ? overview.data?.as_of ?? '2026-11-25T21:00:00Z' : null}>{children}</ClockProvider>
}

export function App() {
  return (
    <StillProvider>
      <ShellDataProvider>
        <Clocked>
          <UIProvider>
            {/* HashRouter so dist/index.html also works when opened straight from disk */}
            <HashRouter>
              <Routes>
                <Route element={<AppShell />}>
                  <Route index element={page(<Overview />)} />
                  <Route path="today" element={page(<Today />)} />
                  <Route path="needs-you" element={page(<NeedsYou />)} />
                  <Route path="decisions" element={page(<Decisions />)} />
                  <Route path="readiness" element={page(<Readiness />)} />
                  <Route path="hold" element={page(<Hold />)} />
                  <Route path="hunt" element={page(<Hunting />)} />
                  <Route path="hunt/:id" element={page(<Hunting />)} />
                  <Route path="crypto" element={page(<Crypto />)} />
                  <Route path="reports" element={page(<Reports />)} />
                  <Route path="system" element={page(<System />)} />
                  <Route path="kit" element={page(<Kit />)} />
                  <Route path="*" element={<Navigate to="/" replace />} />
                </Route>
              </Routes>
            </HashRouter>
          </UIProvider>
        </Clocked>
      </ShellDataProvider>
    </StillProvider>
  )
}
