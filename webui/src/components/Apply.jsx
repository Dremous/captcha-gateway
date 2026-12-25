import React, { useEffect, useState } from 'react'
import { publicApi } from '../api'
import { ADMIN_URL, copyToClipboard } from '../utils'
import Icon from './Icons.jsx'

export default function Apply() {
  const [status, setStatus] = useState({ loading: true, enabled: false, ip_daily_limit: 1, public_base_url: '', error: '' })
  const [name, setName] = useState('')
  const [purpose, setPurpose] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)
  const [copiedTarget, setCopiedTarget] = useState('')

  useEffect(() => {
    document.title = '申请 API Key · captcha-gateway'
    let alive = true
    publicApi
      .status()
      .then((data) => {
        if (!alive) return
        setStatus({
          loading: false,
          enabled: Boolean(data.enabled),
          ip_daily_limit: data.ip_daily_limit || 1,
          public_base_url: data.public_base_url || '',
          error: '',
        })
      })
      .catch((err) => {
        if (!alive) return
        setStatus({
          loading: false,
          enabled: false,
          ip_daily_limit: 1,
          public_base_url: '',
          error: err.message || '无法获取申请状态',
        })
      })
    return () => {
      alive = false
    }
  }, [])

  async function submit(event) {
    event.preventDefault()
    const trimmedName = name.trim()
    if (!trimmedName) {
      setError('请填写应用名称，例如「签到脚本」')
      return
    }
    setBusy(true)
    setError('')
    try {
      const data = await publicApi.apply(trimmedName, purpose.trim())
      setResult({ key: data.key, record: data.record })
      setCopiedTarget('')
    } catch (err) {
      setError(err.message || '申请 API Key 失败')
    } finally {
      setBusy(false)
    }
  }

  async function copyText(text, target) {
    try {
      await copyToClipboard(text)
      setCopiedTarget(target)
      window.setTimeout(() => setCopiedTarget((value) => (value === target ? '' : value)), 2000)
    } catch {
      setError('浏览器不允许自动复制，请手动选中复制')
    }
  }

  const apiBase = (status.public_base_url || window.location.origin).replace(/\/+$/, '')
  const apiEndpoint = `${apiBase}/solve`
  const exampleKey = result?.key || '你的APIKey'
  const exampleUrl = `${apiEndpoint}?version=4&captcha_id=你的captcha_id&risk_type=slide`
  const bundleText = result
    ? `接口地址：${apiEndpoint}\nAPI Key：${result.key}\n请求头：X-API-Key: ${result.key}`
    : ''

  return (
    <div className="login-page">
      <div className="login-glow login-glow-a" />
      <div className="login-glow login-glow-b" />
      <div className="login-card apply-card">
        <div className="login-brand">
          <span className="brand-mark">
            <Icon name="shield" size={26} />
          </span>
          <div>
            <div className="brand-name">captcha-gateway</div>
            <div className="brand-sub">验证码网关 · API Key 自助申请</div>
          </div>
        </div>

        <h1>申请 API Key</h1>
        <p className="login-desc">
          填写应用名称后立即发放一个「cgw_」开头的 Key，用于在请求头 <code>X-API-Key</code>{' '}
          中调用打码服务。完整 Key 只显示一次，请及时保存。
        </p>

        <div className="apply-endpoint">
          <div className="field-label">接口地址</div>
          <div className="secret-box">
            <code>{apiEndpoint}</code>
            <button
              type="button"
              className="button button-ghost button-small"
              onClick={() => copyText(apiEndpoint, 'endpoint')}
            >
              <Icon name={copiedTarget === 'endpoint' ? 'check' : 'copy'} size={16} />
              {copiedTarget === 'endpoint' ? '已复制' : '复制接口地址'}
            </button>
          </div>
          <div className="hint-line">
            域名由管理员在后台「系统设置」中配置；未配置时使用当前访问域名。
          </div>
        </div>

        {status.loading ? (
          <div className="page-loading apply-loading">
            <div className="boot-spinner" />
            <span>正在检查申请通道…</span>
          </div>
        ) : status.error ? (
          <div className="alert alert-error">
            <Icon name="alert" size={18} />
            <span>{status.error}</span>
          </div>
        ) : !status.enabled ? (
          <div className="alert alert-warn">
            <Icon name="alert" size={18} />
            <span>自助申请暂未开放，请联系管理员获取 API Key。</span>
          </div>
        ) : result ? (
          <section className="secret-panel apply-secret">
            <div className="secret-head">
              <div>
                <h2>API Key 已生成</h2>
                <p>请立即保存。完整 Key 只显示这一次，关闭页面后无法再次查看。</p>
              </div>
              <button
                type="button"
                className="button button-ghost button-small"
                onClick={() => {
                  setResult(null)
                  setCopiedTarget('')
                  setError('')
                }}
              >
                我已保存
              </button>
            </div>
            <div className="secret-box">
              <code>{result.key}</code>
              <button
                type="button"
                className="button button-primary"
                onClick={() => copyText(result.key, 'key')}
              >
                <Icon name={copiedTarget === 'key' ? 'check' : 'copy'} size={17} />
                {copiedTarget === 'key' ? '已复制' : '复制 Key'}
              </button>
            </div>
            <div className="apply-copy-row">
              <button
                type="button"
                className="button button-primary button-block"
                onClick={() => copyText(bundleText, 'bundle')}
              >
                <Icon name={copiedTarget === 'bundle' ? 'check' : 'copy'} size={17} />
                {copiedTarget === 'bundle' ? '已复制接口地址和 Key' : '一键复制接口地址和 API Key'}
              </button>
            </div>
            <div className="secret-meta">
              应用名称：{result.record?.name}
              {result.record?.purpose ? ` · 用途：${result.record.purpose}` : ''} · 调用时放到请求头{' '}
              <code>X-API-Key</code>
            </div>
          </section>
        ) : (
          <form className="apply-form" onSubmit={submit}>
            <div className="field-group">
              <label className="field-label" htmlFor="apply-name">
                应用名称
              </label>
              <input
                id="apply-name"
                className="input"
                value={name}
                maxLength={64}
                onChange={(event) => setName(event.target.value)}
                placeholder="例如：签到脚本 / 个人测试"
                autoFocus
              />
            </div>
            <div className="field-group">
              <label className="field-label" htmlFor="apply-purpose">
                用途说明（可选）
              </label>
              <input
                id="apply-purpose"
                className="input"
                value={purpose}
                maxLength={200}
                onChange={(event) => setPurpose(event.target.value)}
                placeholder="简单说明用途，方便管理员识别"
              />
            </div>
            {error && (
              <div className="alert alert-error">
                <Icon name="alert" size={18} />
                <span>{error}</span>
              </div>
            )}
            <button className="button button-primary button-block" type="submit" disabled={busy}>
              {busy ? '正在申请…' : '申请 API Key'}
            </button>
            <div className="apply-policy">
              每个 IP 每 24 小时最多申请 {status.ip_daily_limit} 个 Key；管理员可在后台随时停用或撤销。
            </div>
          </form>
        )}

        {result && error && (
          <div className="alert alert-error apply-copy-error">
            <Icon name="alert" size={18} />
            <span>{error}</span>
          </div>
        )}

        <div className="apply-usage">
          <div className="apply-usage-title">调用示例</div>
          <p>拿到 Key 后，在请求头中携带它调用打码接口：</p>
          <pre>{`curl -H "X-API-Key: ${exampleKey}" \\\n  "${exampleUrl}"`}</pre>
          <p className="apply-usage-note">接口地址固定为 <code>/solve</code>，域名可在管理后台「系统设置」中配置。</p>
        </div>

        <div className="login-foot">
          <a href={ADMIN_URL}>管理员登录</a>
        </div>
      </div>
    </div>
  )
}
