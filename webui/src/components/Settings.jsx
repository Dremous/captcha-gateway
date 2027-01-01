import React, { useEffect, useState } from 'react'
import { api } from '../api'
import Icon from './Icons.jsx'

export default function Settings() {
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [publicBaseUrl, setPublicBaseUrl] = useState('')
  const [localhostBypass, setLocalhostBypass] = useState(false)
  const [cidrsText, setCidrsText] = useState('')
  const [error, setError] = useState('')
  const [saved, setSaved] = useState('')

  async function load() {
    setLoading(true)
    setError('')
    try {
      const data = await api.settings()
      const settings = data.settings || {}
      setPublicBaseUrl(settings.public_base_url || '')
      setLocalhostBypass(Boolean(settings.localhost_bypass))
      setCidrsText((settings.ip_bypass_cidrs || []).join('\n'))
    } catch (err) {
      setError(err.message || '加载系统设置失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [])

  async function save(event) {
    event.preventDefault()
    setSaving(true)
    setError('')
    setSaved('')
    try {
      const data = await api.updateSettings({
        public_base_url: publicBaseUrl,
        localhost_bypass: localhostBypass,
        ip_bypass_cidrs: cidrsText,
      })
      const settings = data.settings || {}
      setPublicBaseUrl(settings.public_base_url || '')
      setLocalhostBypass(Boolean(settings.localhost_bypass))
      setCidrsText((settings.ip_bypass_cidrs || []).join('\n'))
      setSaved('设置已保存，立即生效')
    } catch (err) {
      setError(err.message || '保存设置失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="page-stack">
      {error && (
        <div className="alert alert-error">
          <Icon name="alert" size={18} />
          <span>{error}</span>
        </div>
      )}

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>系统设置</h2>
            <p>配置对外接口域名与调用方免鉴权规则。</p>
          </div>
          <button
            type="button"
            className="button button-ghost"
            onClick={load}
            disabled={loading || saving}
          >
            <Icon name="refresh" size={17} />
            刷新
          </button>
        </div>

        {loading ? (
          <div className="page-loading">
            <div className="boot-spinner" />
            <span>正在加载设置…</span>
          </div>
        ) : (
          <form className="settings-form" onSubmit={save}>
            <div className="field-group">
              <label className="field-label" htmlFor="public-base-url">
                接口访问域名
              </label>
              <input
                id="public-base-url"
                className="input"
                value={publicBaseUrl}
                maxLength={300}
                spellCheck={false}
                onChange={(event) => setPublicBaseUrl(event.target.value)}
                placeholder="https://captcha.example.com"
              />
              <div className="hint-line">
                用于自助申请页和导航页展示、复制接口地址，最终地址为「域名/solve」。
                可填写完整 http(s) 地址或裸域名，裸域名自动补全 https://；留空则使用当前访问页面的域名。
              </div>
            </div>

            <div className="setting-row">
              <div className="setting-copy">
                <div className="setting-title">本机免鉴权</div>
                <div className="setting-desc">
                  默认关闭。开启后，来源为 <code>127.0.0.0/8</code>、<code>::1</code> 或 IPv4
                  映射回环地址的请求，调用打码接口时无需携带 API Key。若服务通过本机反向代理、FRP
                  或 <code>--network host</code> 对外提供服务，请勿开启，否则公网请求可能被当作本机请求。
                </div>
              </div>
              <label className="switch" title={localhostBypass ? '已开启' : '已关闭'}>
                <input
                  type="checkbox"
                  checked={localhostBypass}
                  onChange={(event) => setLocalhostBypass(event.target.checked)}
                  aria-label="本机免鉴权"
                />
                <span className="switch-slider" />
              </label>
            </div>

            <div className="field-group">
              <label className="field-label" htmlFor="ip-bypass-cidrs">
                IP 子网白名单
              </label>
              <textarea
                id="ip-bypass-cidrs"
                className="input textarea"
                value={cidrsText}
                rows={6}
                spellCheck={false}
                onChange={(event) => setCidrsText(event.target.value)}
                placeholder={'192.168.0.0/24\n10.0.0.0/8\nfd00::/8'}
              />
              <div className="hint-line">
                每行一个 IPv4/IPv6 子网或单个 IP，也支持逗号分隔；留空表示关闭子网免鉴权。
                非法 CIDR 会在保存时拒绝，不会部分保存。
              </div>
            </div>

            {saved && (
              <div className="alert alert-success">
                <Icon name="check" size={18} />
                <span>{saved}</span>
              </div>
            )}

            <div className="settings-actions">
              <button className="button button-primary" type="submit" disabled={saving}>
                <Icon name="check" size={17} />
                {saving ? '正在保存…' : '保存设置'}
              </button>
            </div>
          </form>
        )}
      </section>

      <section className="panel settings-note">
        <div className="panel-head">
          <div>
            <h2>说明</h2>
          </div>
        </div>
        <ul className="settings-list">
          <li>接口访问域名只在页面展示和复制时使用，不会改变服务实际监听地址；留空时使用当前访问域名。</li>
          <li>免鉴权只作用于打码接口 <code>/solve</code>；<code>/admin</code> 和 <code>/api/admin</code> 始终需要管理员登录。</li>
          <li>只按实际连接来源 IP 判断，不读取可伪造的 <code>X-Forwarded-For</code> 请求头。</li>
          <li>
            服务位于反向代理、FRP 本机转发或 <code>--network host</code> 代理之后时，公网请求的来源可能显示为
            代理或回环地址。此时不要开启本机免鉴权，也不要把代理地址/子网加入白名单，否则会绕过 API Key 校验。
          </li>
          <li>命中免鉴权的请求在「打码记录」中显示为「本机免鉴权」或「IP 白名单免鉴权」。</li>
          <li>设置在保存后立即生效，并持久化到 SQLite 数据卷，重启容器不会丢失。</li>
          <li>
            Docker 默认端口映射下，宿主机访问容器端口通常显示为网桥网关 IP；仅在确认对应网段
            只包含可信本机程序、且不会被反向代理或转发服务共用时，才可加入白名单。
          </li>
        </ul>
      </section>
    </div>
  )
}
