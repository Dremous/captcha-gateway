import React, { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { codeLabel, formatMs, formatPercent, formatTs } from '../utils'
import { versionCount } from '../stats'
import Icon from './Icons.jsx'
import TrendChart from './TrendChart.jsx'

function StatCard({ label, value, foot, tone = 'indigo', icon }) {
  return (
    <div className={`stat-card tone-${tone}`}>
      <div className="stat-top">
        <span className="stat-label">{label}</span>
        <span className="stat-icon">
          <Icon name={icon} size={20} />
        </span>
      </div>
      <div className="stat-value">{value}</div>
      <div className="stat-foot">{foot}</div>
    </div>
  )
}

export default function Dashboard() {
  const [overview, setOverview] = useState(null)
  const [series, setSeries] = useState([])
  const [range, setRange] = useState('24h')
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [updatedAt, setUpdatedAt] = useState(null)

  const load = useCallback(
    async (rangeValue, silent = false) => {
      if (!silent) setLoading(true)
      try {
        const [ov, ts] = await Promise.all([
          api.overview(),
          api.timeseries(rangeValue),
        ])
        setOverview(ov)
        setSeries(ts.buckets || [])
        setUpdatedAt(new Date())
        setError('')
      } catch (err) {
        setError(err.message || '加载仪表盘数据失败')
      } finally {
        setLoading(false)
        setRefreshing(false)
      }
    },
    [],
  )

  useEffect(() => {
    load(range)
  }, [range, load])

  useEffect(() => {
    const timer = window.setInterval(() => {
      load(range, true)
    }, 15000)
    return () => window.clearInterval(timer)
  }, [range, load])

  function refresh() {
    setRefreshing(true)
    load(range, true)
  }

  if (loading && !overview) {
    return (
      <div className="page-loading">
        <div className="boot-spinner" />
        <span>正在读取仪表盘…</span>
      </div>
    )
  }

  const today = overview?.today || {}
  const all = overview?.all || {}
  const versions = overview?.versions || {}
  const codes = overview?.codes || []
  const keyStats = overview?.keys || { total: 0, enabled: 0 }
  const recent = overview?.recent || []
  const versionTotal =
    versionCount(versions, 'v3') + versionCount(versions, 'v4')
  const maxCodeCount = Math.max(1, ...codes.map((item) => item.count))

  return (
    <div className="page-stack">
      {error && (
        <div className="alert alert-error">
          <Icon name="alert" size={18} />
          <span>{error}</span>
        </div>
      )}

      <div className="stat-grid">
        <StatCard
          label="今日打码"
          value={today.total ?? 0}
          foot={`累计打码 ${all.total ?? 0} 次`}
          tone="indigo"
          icon="dashboard"
        />
        <StatCard
          label="今日打码成功率"
          value={formatPercent(today.success_rate)}
          foot={`成功 ${today.success ?? 0} · 失败 ${today.failed ?? 0} · 仅统计已进入识别`}
          tone="green"
          icon="check"
        />
        <StatCard
          label="平均耗时"
          value={formatMs(today.avg_latency_ms)}
          foot="今日识别平均耗时"
          tone="amber"
          icon="refresh"
        />
        <StatCard
          label="启用中的 API Key"
          value={keyStats.enabled ?? 0}
          foot={`共 ${keyStats.total ?? 0} 个 Key`}
          tone="violet"
          icon="key"
        />
      </div>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>打码趋势</h2>
            <p>
              {range === '24h' ? '最近 24 小时按小时统计' : '最近 7 天按天统计'}
              {updatedAt ? ` · 更新于 ${updatedAt.toLocaleTimeString('zh-CN', { hour12: false })}` : ''}
            </p>
          </div>
          <div className="panel-actions">
            <div className="segmented" role="tablist" aria-label="时间范围">
              <button
                type="button"
                className={range === '24h' ? 'is-active' : ''}
                onClick={() => setRange('24h')}
              >
                24 小时
              </button>
              <button
                type="button"
                className={range === '7d' ? 'is-active' : ''}
                onClick={() => setRange('7d')}
              >
                7 天
              </button>
            </div>
            <button
              type="button"
              className="button button-ghost"
              onClick={refresh}
              disabled={refreshing}
            >
              <Icon name="refresh" size={17} className={refreshing ? 'spin' : ''} />
              刷新
            </button>
          </div>
        </div>
        <TrendChart buckets={series} range={range} />
        <div className="chart-legend">
          <span>
            <i className="legend-dot success" /> 成功
          </span>
          <span>
            <i className="legend-dot failed" /> 失败
          </span>
        </div>
      </section>

      <div className="grid-2">
        <section className="panel">
          <div className="panel-head">
            <div>
              <h2>版本分布</h2>
              <p>今日按验证码版本统计</p>
            </div>
          </div>
          <div className="dist-list">
            {['v3', 'v4'].map((version) => {
              const count = versionCount(versions, version)
              const percent = versionTotal ? Math.round((count / versionTotal) * 100) : 0
              return (
                <div className="dist-row" key={version}>
                  <div className="dist-label">
                    <span className={`version-pill ${version}`}>v{version.slice(1)}</span>
                    <strong>{count} 次</strong>
                  </div>
                  <div className="progress">
                    <span
                      className={`progress-fill ${version}`}
                      style={{ width: `${percent}%` }}
                    />
                  </div>
                  <span className="dist-percent">{percent}%</span>
                </div>
              )
            })}
            {versionTotal === 0 && <div className="empty-inline">今日暂无打码记录</div>}
          </div>
        </section>

        <section className="panel">
          <div className="panel-head">
            <div>
              <h2>结果码分布</h2>
              <p>今日按返回 code 统计</p>
            </div>
          </div>
          {codes.length === 0 ? (
            <div className="empty-inline">今日暂无打码记录</div>
          ) : (
            <div className="code-list">
              {codes.slice(0, 6).map((item) => (
                <div className="code-row" key={`${item.code}-${item.success}`}>
                  <span className={`code-badge ${item.code === 0 ? 'ok' : 'bad'}`}>
                    {item.code}
                  </span>
                  <span className="code-name">{codeLabel(item.code)}</span>
                  <div className="code-meter">
                    <span
                      className={`code-meter-fill ${item.code === 0 ? 'ok' : 'bad'}`}
                      style={{ width: `${Math.max(6, (item.count / maxCodeCount) * 100)}%` }}
                    />
                  </div>
                  <strong className="code-count">{item.count}</strong>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>最近打码记录</h2>
            <p>最新 8 条打码记录</p>
          </div>
        </div>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>Key</th>
                <th>版本</th>
                <th>结果</th>
                <th>耗时</th>
                <th>请求 ID</th>
              </tr>
            </thead>
            <tbody>
              {recent.length === 0 ? (
                <tr>
                  <td colSpan={6} className="empty-cell">
                    暂无打码记录
                  </td>
                </tr>
              ) : (
                recent.map((item) => (
                  <tr key={item.id}>
                    <td className="nowrap">{formatTs(item.created_at)}</td>
                    <td>{item.key_name || '—'}</td>
                    <td>
                      <span className={`version-pill v${item.version || '3'}`}>
                        v{item.version || '?'}
                      </span>
                    </td>
                    <td>
                      <span className={`code-badge ${item.code === 0 ? 'ok' : 'bad'}`}>
                        {item.code}
                      </span>
                      <span className="result-text">{codeLabel(item.code)}</span>
                    </td>
                    <td className="nowrap">{formatMs(item.latency_ms)}</td>
                    <td className="mono">{item.request_id || '—'}</td>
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