import React, { useEffect, useState } from 'react'
import { api } from '../api'
import { copyToClipboard, formatPercent, formatTs } from '../utils'
import Icon from './Icons.jsx'

export default function Keys() {
  const [keys, setKeys] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [name, setName] = useState('')
  const [creating, setCreating] = useState(false)
  const [newKey, setNewKey] = useState(null)
  const [copied, setCopied] = useState(false)
  const [busyId, setBusyId] = useState(null)

  async function loadKeys(silent = false) {
    if (!silent) setLoading(true)
    try {
      const data = await api.keys()
      setKeys(data.keys || [])
      setError('')
    } catch (err) {
      setError(err.message || '加载 API Key 失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadKeys()
  }, [])

  async function create(event) {
    event.preventDefault()
    const trimmed = name.trim()
    if (!trimmed) {
      setError('请先填写 Key 名称，例如「签到客户端」')
      return
    }
    setCreating(true)
    setError('')
    try {
      const data = await api.createKey(trimmed)
      setNewKey({ key: data.key, record: data.record })
      setCopied(false)
      setName('')
      await loadKeys(true)
    } catch (err) {
      setError(err.message || '生成 API Key 失败')
    } finally {
      setCreating(false)
    }
  }

  async function copyKey() {
    if (!newKey) return
    try {
      await copyToClipboard(newKey.key)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch {
      setError('浏览器不允许自动复制，请手动选中复制')
    }
  }

  async function toggle(record) {
    setBusyId(record.id)
    setError('')
    try {
      const data = await api.toggleKey(record.id, !record.enabled)
      setKeys((items) =>
        items.map((item) => (item.id === record.id ? data.record : item)),
      )
    } catch (err) {
      setError(err.message || '更新 API Key 状态失败')
    } finally {
      setBusyId(null)
    }
  }

  async function remove(record) {
    const ok = window.confirm(
      `确认撤销「${record.name}」？撤销后使用该 Key 的请求会立即返回 40101，且无法恢复。`,
    )
    if (!ok) return
    setBusyId(record.id)
    setError('')
    try {
      await api.deleteKey(record.id)
      setKeys((items) => items.filter((item) => item.id !== record.id))
      if (newKey && newKey.record.id === record.id) setNewKey(null)
    } catch (err) {
      setError(err.message || '撤销 API Key 失败')
    } finally {
      setBusyId(null)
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

      {newKey && (
        <section className="secret-panel">
          <div className="secret-head">
            <div>
              <h2>API Key 已生成</h2>
              <p>
                请立即保存。完整 Key 只显示这一次，关闭后无法再次查看，只能重新生成。
              </p>
            </div>
            <button
              type="button"
              className="button button-ghost button-small"
              onClick={() => setNewKey(null)}
            >
              我已保存
            </button>
          </div>
          <div className="secret-box">
            <code>{newKey.key}</code>
            <button type="button" className="button button-primary" onClick={copyKey}>
              <Icon name={copied ? 'check' : 'copy'} size={17} />
              {copied ? '已复制' : '复制 Key'}
            </button>
          </div>
          <div className="secret-meta">
            名称：{newKey.record?.name} · 前缀：{newKey.record?.key_prefix}… · 调用时放到请求头
            <code>X-API-Key</code>
          </div>
        </section>
      )}

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>生成新 API Key</h2>
            <p>为不同调用方分别下发 Key，便于统计调用量并随时停用或撤销。</p>
          </div>
        </div>
        <form className="create-key-form" onSubmit={create}>
          <label className="field-label sr-only" htmlFor="key-name">
            Key 名称
          </label>
          <input
            id="key-name"
            className="input"
            value={name}
            maxLength={64}
            onChange={(event) => setName(event.target.value)}
            placeholder="输入备注名，例如：本地签到脚本 / 测试环境"
          />
          <button className="button button-primary" type="submit" disabled={creating}>
            <Icon name="plus" size={18} />
            {creating ? '生成中…' : '下发 API Key'}
          </button>
        </form>
        <div className="hint-line">
          调用方在请求头携带 <code>X-API-Key: cgw_...</code>。环境变量 <code>API_KEY</code>{' '}
          仍然兼容；新生成的 Key 会持久化到 SQLite，并按 Key 统计进入识别流程的调用量与打码成功率。
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>API Key 列表</h2>
            <p>共 {keys.length} 个 Key</p>
          </div>
          <button
            type="button"
            className="button button-ghost"
            onClick={() => loadKeys(true)}
            disabled={loading}
          >
            <Icon name="refresh" size={17} />
            刷新
          </button>
        </div>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>名称</th>
                <th>Key 前缀</th>
                <th>状态</th>
                <th>累计调用</th>
                <th>打码成功率</th>
                <th>最后使用</th>
                <th>创建时间</th>
                <th className="align-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {loading && keys.length === 0 ? (
                <tr>
                  <td colSpan={8} className="empty-cell">
                    正在加载…
                  </td>
                </tr>
              ) : keys.length === 0 ? (
                <tr>
                  <td colSpan={8} className="empty-cell">
                    还没有 API Key，在上方填写名称生成第一个。
                  </td>
                </tr>
              ) : (
                keys.map((record) => (
                  <tr key={record.id}>
                    <td>
                      <strong>{record.name}</strong>
                      <div className="key-tags">
                        <span
                          className={`source-badge ${record.source === 'self_service' ? 'self' : 'admin'}`}
                        >
                          {record.source === 'self_service' ? '自助申请' : '管理员'}
                        </span>
                        {record.purpose && (
                          <span className="key-purpose" title={record.purpose}>
                            {record.purpose}
                          </span>
                        )}
                      </div>
                      {record.created_ip && (
                        <div className="key-ip">申请 IP：{record.created_ip}</div>
                      )}
                    </td>
                    <td className="mono">{record.key_prefix}••••••</td>
                    <td>
                      <span className={`status-pill ${record.enabled ? 'on' : 'off'}`}>
                        {record.enabled ? '启用中' : '已停用'}
                      </span>
                    </td>
                    <td>{record.use_count}</td>
                    <td>{record.success_rate === null ? '—' : formatPercent(record.success_rate)}</td>
                    <td className="nowrap">{formatTs(record.last_used_at)}</td>
                    <td className="nowrap">{formatTs(record.created_at, false)}</td>
                    <td className="align-right">
                      <div className="row-actions">
                        <button
                          type="button"
                          className="button button-mini"
                          onClick={() => toggle(record)}
                          disabled={busyId === record.id}
                        >
                          {record.enabled ? '停用' : '启用'}
                        </button>
                        <button
                          type="button"
                          className="button button-mini button-danger"
                          onClick={() => remove(record)}
                          disabled={busyId === record.id}
                        >
                          <Icon name="trash" size={15} />
                          撤销
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}