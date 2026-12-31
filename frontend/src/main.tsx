import { createRoot } from 'react-dom/client'
import { lazy, Suspense, useState } from 'react'
import {
  BrowserRouter,
  Link,
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import {
  House,
  Search,
  Files,
  History,
  ChartNoAxesCombined,
  ShieldCheck,
  PanelLeft,
  Menu,
  X,
  Settings,
  SquarePen,
} from 'lucide-react'
import { cache, signOut, useData, useSession, type Schema } from './api'
import { Auth } from './Auth'
import { Brand, Feedback, roles, Theme } from './ui'
import { Chat, Conversation, HistoryPage, SearchPage } from './Chat'
import { Admin, SettingsPage, Analytics } from './Admin'
import './fonts.css'
import './style.css'

const Documents = lazy(async () => ({ default: (await import('./Documents')).Documents }))
const DocumentPage = lazy(async () => ({ default: (await import('./Documents')).DocumentPage }))

document.documentElement.dataset.theme = localStorage.getItem('theme') ?? 'light'
function App() {
  const active = useSession((s) => !!s.refresh)
  const profile = useData<Schema['Profile']>('/auth/me', active)
  if (!active) return <Auth />
  if (!profile.data || profile.error)
    return (
      <main className="page">
        <Feedback busy={profile.isPending} error={profile.error} />
        {profile.error && (
          <>
            <button onClick={() => profile.refetch()}>Повторить</button>
            <button onClick={signOut}>Выйти</button>
          </>
        )}
      </main>
    )
  return <Workspace key={profile.data.session_id} me={profile.data} />
}
function Workspace({ me }: { me: Schema['Profile'] }) {
  const [open, setOpen] = useState(false)
  const [compact, setCompact] = useState(false)
  const nav = useNavigate()
  const loc = useLocation()
  const admin = ['admin', 'owner'].includes(me.role)
  const recent = useData<Schema['HistoryItem'][]>('/chat/history?limit=5')
  const links = [
    ['/', 'Главная', House],
    ['/search', 'Поиск', Search],
    ['/documents', 'Документы', Files],
    ['/history', 'История', History],
    ...(admin ? [['/analytics', 'Аналитика', ChartNoAxesCombined] as const] : []),
    ...(admin || me.is_superadmin ? [['/admin', 'Управление', ShieldCheck] as const] : []),
  ] as const
  return (
    <div
      className={'shell ' + (open ? 'open ' : '') + (compact ? 'compact' : '')}
      onKeyDown={(e) => {
        if (e.key === 'Escape') setOpen(false)
      }}
    >
      {open && (
        <button aria-label="Закрыть навигацию" className="shade" onClick={() => setOpen(false)} />
      )}
      <aside
        onClick={(e) => {
          if ((e.target as Element).closest('a')) setOpen(false)
        }}
      >
        <div className="bar">
          <Link to="/">
            <Brand />
          </Link>
          <button className="icon mobile" title="Закрыть" onClick={() => setOpen(false)}>
            <X />
          </button>
        </div>
        <nav>
          {links.map(([to, label, Icon]) => (
            <NavLink key={to} to={to} title={label}>
              <Icon />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>
        {!recent.error && !!recent.data?.length && (
          <section className="recent">
            <small>Недавние вопросы</small>
            {recent.data.map((h) => (
              <Link key={h.id} to={'/chat/' + h.id}>
                {h.question}
              </Link>
            ))}
          </section>
        )}
        <Link className="identity" to="/settings" title="Настройки">
          <strong className="avatar">{me.email.slice(0, 2).toUpperCase()}</strong>
          <div>
            <b>{me.email}</b>
            <small>{roles[me.role]}</small>
          </div>
          <Settings />
        </Link>
      </aside>
      <main>
        <header className="bar">
          <div className="row">
            <button
              title="Боковая панель"
              className="icon desktop"
              onClick={() => setCompact(!compact)}
            >
              <PanelLeft />
            </button>
            <button title="Меню" className="icon mobile" onClick={() => setOpen(true)}>
              <Menu />
            </button>
            <span className="mobile">
              <Brand />
            </span>
          </div>
          <div className="row">
            <Theme />
            <button onClick={() => nav('/')}>
              <SquarePen />
              Новый чат
            </button>
          </div>
        </header>
        <Suspense fallback={<Feedback busy />}>
          <Routes>
            <Route path="/" element={<Chat key={loc.key} me={me} />} />
            <Route path="/chat/:id" element={<Conversation key={loc.key} me={me} />} />
            <Route path="/history" element={<HistoryPage key={loc.key} />} />
            <Route path="/search" element={<SearchPage />} />
            <Route path="/documents" element={<Documents me={me} />} />
            <Route path="/documents/:id" element={<DocumentPage key={loc.key} me={me} />} />
            <Route path="/settings" element={<SettingsPage me={me} />} />
            {admin && <Route path="/analytics" element={<Analytics />} />}
            {(admin || me.is_superadmin) && <Route path="/admin" element={<Admin me={me} />} />}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </main>
    </div>
  )
}
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={cache}>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </QueryClientProvider>,
)
