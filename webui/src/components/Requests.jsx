import React, { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { codeLabel, formatMs, formatTs } from '../utils'
import Icon from './Icons.jsx'

const PAGE_SIZE = 20

export default function Requests({ scope = 'attempted' }) {
  const isErrors = scope === 'invalid'
  const title = isErrors ? '错误日志' : '打码记录'
  const loadErrorText = isErrors ? '加载错误日志失败' : '加载打码记录失败'
  const loadingText = isErrors ? '正在加载错误日志…' : '正在加载打码记录…'
  const emptyText = isErrors ? '暂无符合条件的错误日志' : '暂无符合条件的打码记录'
  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [keys, setKeys] = useState([])
  const [filters, setFilters] = useState({ version: '', status: '', key_id: '' })
  const [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await api.requests({
        limit: PAGE_SIZE,
        offset,
        scope,
        version: filters.version,
        status: filters.status,
        key_id: filters.key_id,
      })
      setItems(data.items || [])
      setTotal(data.total || 0)
      setError('')
    } catch (err) {
      setError(err.message || loadErrorText)
    } finally {
      setLoading(false)
    }
  }, [filters, offset, scope, loadErrorText])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    api
      .keys()
      .then((data) => setKeys(data.keys || []))
      .catch(() => {})
  }, [])

  function updateFilter(field, value) {
    setFilters((prev) => ({ ...prev, [field]: value }))
    setOffset(0)
  }

  function resetFilters() {
    setFilters({ version: '', status: '', key_id: '' })
    setOffset(0)
  }

  const page = Math.floor(offset / PAGE_SIZE) + 1
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const hasFilters = Boolean(filters.version || (!isErrors && filters.status) || filters.key_id)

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
            <h2>{title}</h2>
            <p>
              {isErrors
                ? `共 ${total} 条未进入识别的调用，包含鉴权失败、缺少参数、限流与排队失败`
                : `共 ${total} 条已进入识别流程的记录`}
            </p>
          </div>
          <button
            type="button"
            className="button button-ghost"
            onClick={load}
            disabled={loading}
          >
            <Icon name="refresh" size={17} className={loading ? 'spin' : ''} />
            刷新
          </button>
        </div>

        <div className="filter-bar">
          <label className="filter-field">
            <span>版本</span>
            <select
              className="select"
              value={filters.version}
              onChange={(event) => updateFilter('version', event.target.value)}
            >
              <option value="">全部版本</option>
              <option value="3">v3</option>
              <option value="4">v4</option>
            </select>
          </label>
          {!isErrors && (
            <label className="filter-field">
              <span>结果</span>
              <select
                className="select"
                value={filters.status}
                onChange={(event) => updateFilter('status', event.target.value)}
              >
                <option value="">全部结果</option>
                <option value="success">成功</option>
                <option value="fail">失败</option>
              </select>
            </label>
          )}
          <label className="filter-field">
            <span>API Key</span>
            <select
              className="select"
              value={filters.key_id}
              onChange={(event) => updateFilter('key_id', event.target.value)}
            >
              <option value="">全部 Key</option>
              {keys.map((record) => (
                <option key={record.id} value={record.id}>
                  {record.name}（{record.key_prefix}…）
                </option>
              ))}
            </select>
          </label>
          {hasFilters && (
            <button type="button" className="button button-ghost" onClick={resetFilters}>
              重置筛选
            </button>
          )}
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>请求 ID</th>
                <th>版本</th>
                <th>题型 / 阶段</th>
                <th>Key</th>
                <th>结果</th>
                <th>耗时</th>
                <th>来源 IP</th>
                <th>错误信息</th>
              </tr>
            </thead>
            <tbody>
              {loading && items.length === 0 ? (
                <tr>
                  <td colSpan={9} className="empty-cell">
                    {loadingText}
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={9} className="empty-cell">
                    {emptyText}
                  </td>
                </tr>
              ) : (
                items.map((item) => (
                  <tr key={item.id}>
                    <td className="nowrap">{formatTs(item.created_at)}</td>
                    <td className="mono">{item.request_id || '—'}</td>
                    <td>
                      <span className={`version-pill v${item.version || '3'}`}>
                        v{item.version || '?'}
                      </span>
                    </td>
                    <td className="nowrap">
                      {item.captcha_type || item.error_stage ? (
                        <span
                          className="stage-tags"
                          title={
                            item.challenge_expired
                              ? 'challenge 已消耗，需要重新获取验证码'
                              : ''
                          }
                        >
                          {item.captcha_type && (
                            <span className="version-pill">{item.captcha_type}</span>
                          )}
                          {item.error_stage && (
                            <span className="stage-label">{item.error_stage}</span>
                          )}
                          {item.solver && item.error_stage && (
                            <span className="stage-solver">{item.solver}</span>
                          )}
                          {item.challenge_expired && (
                            <span className="stage-expired">已消耗</span>
                          )}
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td>{item.key_name || '—'}</td>
                    <td className="nowrap">
                      <span className={`code-badge ${item.code === 0 ? 'ok' : 'bad'}`}>
                        {item.code}
                      </span>
                      <span className="result-text">{codeLabel(item.code)}</span>
                    </td>
                    <td className="nowrap">{formatMs(item.latency_ms)}</td>
                    <td className="mono">{item.ip || '—'}</td>
                    <td className="error-cell" title={item.error || ''}>
                      {item.code === 0 ? '—' : item.error || '—'}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="pagination">
          <span>
            第 {page} / {pages} 页 · 每页 {PAGE_SIZE} 条
          </span>
          <div className="pagination-actions">
            <button
              type="button"
              className="button button-ghost button-small"
              disabled={offset === 0 || loading}
              onClick={() => setOffset((value) => Math.max(0, value - PAGE_SIZE))}
            >
              上一页
            </button>
            <button
              type="button"
              className="button button-ghost button-small"
              disabled={offset + PAGE_SIZE >= total || loading}
              onClick={() => setOffset((value) => value + PAGE_SIZE)}
            >
              下一页
            </button>
          </div>
        </div>
      </section>
    </div>
  )
}