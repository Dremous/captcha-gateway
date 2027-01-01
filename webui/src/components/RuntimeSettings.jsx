import React, { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import Icon from './Icons.jsx'

function sameValue(item, draftValue, savedValue) {
  if (item.type === 'bool') return Boolean(draftValue) === Boolean(savedValue)
  if (item.type === 'int' || item.type === 'float') {
    const a = String(draftValue ?? '').trim()
    const b = String(savedValue ?? '').trim()
    if (a === '' || b === '') return a === b
    return Number(a) === Number(b)
  }
  return String(draftValue ?? '') === String(savedValue ?? '')
}

function formatValue(item, value) {
  if (item.type === 'bool') return value ? '开启' : '关闭'
  if (value === '' || value === null || value === undefined) return '空'
  return String(value)
}

function sourceLabel(source) {
  if (source === 'webui') return 'WebUI 覆盖'
  if (source === 'env') return '环境变量'
  return '默认值'
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

export default function RuntimeSettings() {
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const [groups, setGroups] = useState([])
  const [items, setItems] = useState([])
  const [draft, setDraft] = useState({})
  const [error, setError] = useState('')
  const [notice, setNotice] = useState(null)

  function applyPayload(data) {
    const nextItems = data.items || []
    setGroups(data.groups || [])
    setItems(nextItems)
    setDraft(Object.fromEntries(nextItems.map((item) => [item.key, item.value])))
  }

  async function load() {
    setLoading(true)
    setError('')
    try {
      const data = await api.runtimeSettings()
      applyPayload(data)
    } catch (err) {
      setError(err.message || '加载运行配置失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [])

  const itemMap = useMemo(
    () => Object.fromEntries(items.map((item) => [item.key, item])),
    [items],
  )

  const dirtyKeys = useMemo(
    () =>
      items
        .filter((item) => !sameValue(item, draft[item.key], item.value))
        .map((item) => item.key),
    [items, draft],
  )
  const dirty = dirtyKeys.length > 0

  useEffect(() => {
    if (!dirty) return undefined
    const handler = (event) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [dirty])

  function setField(key, value) {
    setDraft((prev) => ({ ...prev, [key]: value }))
  }

  function payloadFromDirty() {
    const payload = {}
    for (const key of dirtyKeys) {
      const item = itemMap[key]
      payload[key] = item?.type === 'bool' ? Boolean(draft[key]) : draft[key]
    }
    return payload
  }

  async function refreshWithConfirm() {
    if (dirty && !window.confirm('有未保存的修改，刷新会丢弃这些修改，确认继续？')) return
    setNotice(null)
    await load()
  }

  async function saveOnly(event) {
    event.preventDefault()
    if (!dirty) return
    setSaving(true)
    setError('')
    setNotice(null)
    try {
      const data = await api.updateRuntimeSettings(payloadFromDirty())
      applyPayload(data)
      const restartKeys = data.restart_required || []
      if (restartKeys.length > 0) {
        const labels = restartKeys.map((key) => itemMap[key]?.label || key)
        setNotice({
          type: 'warn',
          text: `配置已保存，但以下项需要重启服务后生效：${labels.join('、')}。可点击「保存并重启服务」。`,
        })
      } else {
        setNotice({ type: 'success', text: '配置已保存并立即生效' })
      }
    } catch (err) {
      setError(err.message || '保存运行配置失败')
    } finally {
      setSaving(false)
    }
  }

  async function currentBootId() {
    try {
      const response = await fetch('/health', { cache: 'no-store' })
      if (!response.ok) return null
      const data = await response.json()
      return data?.boot_id || null
    } catch {
      return null
    }
  }

  async function waitForHealthy(previousBootId, timeoutMs = 60000) {
    const started = Date.now()
    while (Date.now() - started < timeoutMs) {
      try {
        const response = await fetch('/health', { cache: 'no-store' })
        if (response.ok) {
          const data = await response.json()
          if (data?.ok !== false && (!previousBootId || data?.boot_id !== previousBootId)) {
            return true
          }
        }
      } catch {
        // 服务重启期间连接失败属于预期
      }
      await sleep(900)
    }
    return false
  }

  async function saveAndRestart() {
    if (!window.confirm('保存并重启服务会中断当前正在处理的识别请求，确认继续？')) return
    setSaving(true)
    setError('')
    setNotice(null)
    try {
      if (dirty) {
        const data = await api.updateRuntimeSettings(payloadFromDirty())
        applyPayload(data)
      }
      const previousBootId = await currentBootId()
      await api.restartService()
      setRestarting(true)
      setNotice({
        type: 'warn',
        text: '配置已保存，服务正在重启，正在等待恢复…',
      })
      const healthy = await waitForHealthy(previousBootId)
      if (!healthy) {
        throw new Error('等待服务重启超时，请手动刷新页面检查服务状态')
      }
      setNotice({
        type: 'success',
        text: '服务已重启，配置已生效；管理员会话已重置，即将返回登录页…',
      })
      setTimeout(() => window.location.reload(), 1200)
    } catch (err) {
      setError(err.message || '保存并重启服务失败')
      setRestarting(false)
    } finally {
      setSaving(false)
    }
  }

  async function resetField(key) {
    setSaving(true)
    setError('')
    setNotice(null)
    try {
      const data = await api.resetRuntimeSetting(key)
      applyPayload(data)
      setNotice({ type: 'success', text: `${itemMap[key]?.label || key} 已清除 WebUI 覆盖` })
    } catch (err) {
      setError(err.message || '恢复默认值失败')
    } finally {
      setSaving(false)
    }
  }

  function renderInput(item) {
    const disabled = saving || restarting
    const value = draft[item.key]
    if (item.type === 'bool') {
      return (
        <label className="switch runtime-switch" title={value ? '已开启' : '已关闭'}>
          <input
            type="checkbox"
            checked={Boolean(value)}
            disabled={disabled}
            onChange={(event) => setField(item.key, event.target.checked)}
            aria-label={item.label}
          />
          <span className="switch-slider" />
        </label>
      )
    }
    if (item.type === 'enum') {
      return (
        <select
          className="input runtime-input"
          value={value ?? ''}
          disabled={disabled}
          onChange={(event) => setField(item.key, event.target.value)}
          aria-label={item.label}
        >
          {(item.options || []).map((option) => (
            <option key={option} value={option}>
              {option}
            </option>
          ))}
        </select>
      )
    }
    if (item.type === 'int' || item.type === 'float') {
      return (
        <div className="runtime-number-wrap">
          <input
            type="number"
            className="input runtime-input"
            value={value ?? ''}
            min={item.min ?? undefined}
            max={item.max ?? undefined}
            step={item.step || (item.type === 'int' ? '1' : 'any')}
            disabled={disabled}
            onChange={(event) => setField(item.key, event.target.value)}
            aria-label={item.label}
          />
          {item.unit && <span className="runtime-unit">{item.unit}</span>}
        </div>
      )
    }
    return (
      <input
        type="text"
        className="input runtime-input"
        value={value ?? ''}
        maxLength={item.max_length || 500}
        spellCheck={false}
        disabled={disabled}
        placeholder={item.default ? String(item.default) : '留空'}
        onChange={(event) => setField(item.key, event.target.value)}
        aria-label={item.label}
      />
    )
  }

  return (
    <div className="page-stack">
      {error && (
        <div className="alert alert-error">
          <Icon name="alert" size={18} />
          <span>{error}</span>
        </div>
      )}
      {notice && (
        <div className={`alert ${notice.type === 'warn' ? 'alert-warn' : 'alert-success'}`}>
          <Icon name={notice.type === 'warn' ? 'alert' : 'check'} size={18} />
          <span>{notice.text}</span>
        </div>
      )}

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>运行配置</h2>
            <p>
              配置优先级：WebUI 覆盖 &gt; 环境变量 &gt; 默认值。修改保存到 SQLite 数据卷，
              重启容器后仍然保留。
            </p>
          </div>
          <button
            type="button"
            className="button button-ghost"
            onClick={refreshWithConfirm}
            disabled={loading || saving || restarting}
          >
            <Icon name="refresh" size={17} />
            刷新
          </button>
        </div>
        <div className="runtime-tip">
          <Icon name="settings" size={16} />
          <span>
            「保存配置」只应用立即生效项；修改了带「需重启生效」标记的项时，请使用页面底部的
            「保存并重启服务」。重启会中断当前识别请求，并需要重新登录管理后台。
          </span>
        </div>
      </section>

      {loading ? (
        <div className="panel page-loading">
          <div className="boot-spinner" />
          <span>正在加载运行配置…</span>
        </div>
      ) : (
        <form onSubmit={saveOnly} className="runtime-form">
          {groups.map((group) => {
            const groupItems = items.filter((item) => item.group === group.id)
            if (groupItems.length === 0) return null
            return (
              <section className="panel runtime-group" key={group.id}>
                <div className="panel-head">
                  <div>
                    <h2>{group.title}</h2>
                    <p>{group.description}</p>
                  </div>
                </div>
                <div className="runtime-fields">
                  {groupItems.map((item) => (
                    <div className="runtime-field" key={item.key}>
                      <div className="runtime-field-head">
                        <div className="runtime-field-copy">
                          <div className="runtime-field-title">
                            <span>{item.label}</span>
                            <code>{item.env_key}</code>
                            {item.requires_restart && (
                              <span className="config-badge is-warn">需重启生效</span>
                            )}
                            <span className={`config-badge is-${item.source}`}>
                              {sourceLabel(item.source)}
                            </span>
                          </div>
                          <div className="runtime-field-desc">{item.description}</div>
                        </div>
                        <button
                          type="button"
                          className="button button-mini button-ghost"
                          onClick={() => resetField(item.key)}
                          disabled={saving || restarting || dirty || item.source !== 'webui'}
                          title={
                            dirty
                              ? '请先保存或刷新未保存的修改'
                              : item.source !== 'webui'
                                ? '当前没有 WebUI 覆盖'
                                : '清除 WebUI 覆盖，回退到环境变量或默认值'
                          }
                        >
                          恢复默认
                        </button>
                      </div>
                      <div className="runtime-field-control">
                        {renderInput(item)}
                        <div className="runtime-field-meta">
                          默认值：{formatValue(item, item.default)}
                          {item.min !== null && item.min !== undefined ? ` · 最小值：${item.min}` : ''}
                          {item.max !== null && item.max !== undefined
                            ? ` · ${item.strict_max ? '小于' : '最大值'}：${item.max}`
                            : ''}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            )
          })}

          <section className="panel runtime-actions-panel">
            <div className="runtime-actions-copy">
              <div className="runtime-field-title">应用配置</div>
              <div className="runtime-field-desc">
                {dirty
                  ? `有 ${dirtyKeys.length} 项未保存的修改`
                  : '当前没有未保存的修改'}
              </div>
            </div>
            <div className="settings-actions runtime-actions">
              <button
                className="button button-primary"
                type="submit"
                disabled={saving || restarting || !dirty}
              >
                <Icon name="check" size={17} />
                {saving && !restarting ? '正在保存…' : '保存配置'}
              </button>
              <button
                className="button button-danger"
                type="button"
                onClick={saveAndRestart}
                disabled={saving || restarting}
              >
                <Icon name="refresh" size={17} />
                {restarting ? '服务重启中…' : '保存并重启服务'}
              </button>
            </div>
          </section>
        </form>
      )}

      <section className="panel settings-note">
        <div className="panel-head">
          <div>
            <h2>说明</h2>
          </div>
        </div>
        <ul className="settings-list">
          <li>WebUI 配置保存在 SQLite 的 settings 表中，随 <code>/app/data</code> 数据卷持久化。</li>
          <li>清除 WebUI 覆盖并点击「恢复默认」后，会回退到环境变量值；没有环境变量时使用默认值。</li>
          <li><code>V3_WORKERS</code>、<code>V4_MAX_CONCURRENCY</code>、<code>PLAYWRIGHT_CHROMIUM_PATH</code> 需要重启服务后生效。</li>
          <li><code>DATA_DIR</code>、<code>DB_PATH</code>、<code>ADMIN_PASSWORD</code>、<code>TZ</code>、模型路径和 <code>HF_TOKEN</code> 等启动/安全配置仍需在 Docker 环境变量中设置。</li>
          <li>保存并重启服务会在容器内原地重启进程，终端/SSH 连接和 Docker 容器不会被删除，但管理员会话会失效，需要重新登录。</li>
          <li><code>CAPTURE_DIR</code>、<code>V4_CAPTURE_DIR</code> 需要对应目录已挂载进容器且可写。</li>
        </ul>
      </section>
    </div>
  )
}
