import React, { useState } from 'react'
import Apply from './components/Apply.jsx'
import { api } from './api'
import Dashboard from './components/Dashboard.jsx'
import Icon from './components/Icons.jsx'
import Keys from './components/Keys.jsx'
import Login from './components/Login.jsx'
import Requests from './components/Requests.jsx'
import RuntimeSettings from './components/RuntimeSettings.jsx'
import Settings from './components/Settings.jsx'

const NAV = [
  { id: 'dashboard', label: '仪表盘', icon: 'dashboard', desc: '识别概览与趋势' },
  { id: 'keys', label: 'API Key', icon: 'key', desc: '下发与启停 API Key' },
  { id: 'requests', label: '打码记录', icon: 'logs', desc: '已进入识别的打码记录' },
  { id: 'errors', label: '错误日志', icon: 'alert', desc: '未进入识别的调用记录' },
  { id: 'runtime', label: '运行配置', icon: 'sliders', desc: '并发、限流、Playwright 与求解器配置' },
  { id: 'settings', label: '系统设置', icon: 'settings', desc: '访问控制与免鉴权设置' },
]

function isApplyPath() {
  const path = window.location.pathname.replace(/^\/admin(?=\/|$)/, '')
  return path === '/apply' || path.startsWith('/apply/')
}

export default function App() {
  if (isApplyPath()) return <Apply />
  return <AdminApp />
}

function AdminApp() {
  const [session, setSession] = useState({ loading: true, user: null })
  const [page, setPage] = useState('dashboard')

  React.useEffect(() => {
    let alive = true
    api
      .me()
      .then((user) => alive && setSession({ loading: false, user }))
      .catch(() => alive && setSession({ loading: false, user: null }))
    return () => {
      alive = false
    }
  }, [])

  async function logout() {
    try {
      await api.logout()
    } catch {
      // 会话可能已过期，直接回到登录页
    }
    setSession({ loading: false, user: null })
    setPage('dashboard')
  }

  if (session.loading) {
    return (
      <div className="boot-screen">
        <div className="boot-spinner" />
        <span>正在加载管理后台…</span>
      </div>
    )
  }

  if (!session.user) {
    return <Login onLogin={(user) => setSession({ loading: false, user })} />
  }

  const current = NAV.find((item) => item.id === page) || NAV[0]

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <span className="brand-mark">
            <Icon name="shield" size={22} />
          </span>
          <div>
            <div className="brand-name">captcha-gateway</div>
            <div className="brand-sub">管理后台</div>
          </div>
        </div>

        <nav className="nav" aria-label="主导航">
          {NAV.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item ${page === item.id ? 'is-active' : ''}`}
              onClick={() => setPage(item.id)}
            >
              <Icon name={item.icon} size={19} />
              <span>{item.label}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-foot">
          <div className="account-chip">
            <span className="account-avatar">{String(session.user.username || 'A').slice(0, 1).toUpperCase()}</span>
            <div>
              <div className="account-name">{session.user.username || 'admin'}</div>
              <div className="account-role">管理员</div>
            </div>
          </div>
          <button type="button" className="logout-button" onClick={logout}>
            <Icon name="logout" size={17} />
            <span>退出登录</span>
          </button>
        </div>
      </aside>

      <div className="main-wrap">
        <header className="topbar">
          <div>
            <h1>{current.label}</h1>
            <p>{current.desc}</p>
          </div>
          <div className="topbar-meta">
            <span className={`status-dot ${session.user.auth_enabled ? 'is-on' : 'is-off'}`} />
            {session.user.auth_enabled ? '调用鉴权已启用' : '调用鉴权未启用'}
          </div>
        </header>

        <main className="content">
          {page === 'dashboard' && <Dashboard />}
          {page === 'keys' && <Keys />}
          {page === 'requests' && <Requests scope="attempted" />}
          {page === 'errors' && <Requests scope="invalid" />}
          {page === 'runtime' && <RuntimeSettings />}
          {page === 'settings' && <Settings />}
        </main>
      </div>
    </div>
  )
}