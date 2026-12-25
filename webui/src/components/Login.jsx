import React, { useState } from 'react'
import { api } from '../api'
import { APPLY_URL } from '../utils'
import Icon from './Icons.jsx'

export default function Login({ onLogin }) {
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event) {
    event.preventDefault()
    if (!password) {
      setError('请输入管理员密码')
      return
    }
    setBusy(true)
    setError('')
    try {
      await api.login(password)
      const me = await api.me()
      onLogin(me)
    } catch (err) {
      setError(err.message || '登录失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-page">
      <div className="login-glow login-glow-a" />
      <div className="login-glow login-glow-b" />
      <form className="login-card" onSubmit={submit}>
        <div className="login-brand">
          <span className="brand-mark">
            <Icon name="shield" size={26} />
          </span>
          <div>
            <div className="brand-name">captcha-gateway</div>
            <div className="brand-sub">验证码网关管理后台</div>
          </div>
        </div>
        <h1>管理员登录</h1>
        <p className="login-desc">登录后可查看识别仪表盘、管理 API Key 与请求日志。</p>

        <label className="field-label" htmlFor="admin-password">
          管理员密码
        </label>
        <div className="password-wrap">
          <input
            id="admin-password"
            className="input"
            type={showPassword ? 'text' : 'password'}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="输入 ADMIN_PASSWORD"
            autoFocus
            autoComplete="current-password"
          />
          <button
            type="button"
            className="icon-button"
            onClick={() => setShowPassword((value) => !value)}
            aria-label={showPassword ? '隐藏密码' : '显示密码'}
            title={showPassword ? '隐藏密码' : '显示密码'}
          >
            <Icon name="eye" size={18} />
          </button>
        </div>

        {error && (
          <div className="alert alert-error">
            <Icon name="alert" size={18} />
            <span>{error}</span>
          </div>
        )}

        <button className="button button-primary button-block" type="submit" disabled={busy}>
          {busy ? '正在登录…' : '登录'}
        </button>
        <a className="login-apply-link" href={APPLY_URL}>
          <Icon name="key" size={15} />
          需要调用服务？自助申请 API Key
        </a>
        <div className="login-foot">仅限授权管理员访问</div>
      </form>
    </div>
  )
}