import React from 'react'

function niceMax(value) {
  if (value <= 4) return 4
  const power = 10 ** Math.floor(Math.log10(value))
  const n = value / power
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10
  return step * power
}

export default function TrendChart({ buckets, range }) {
  const width = 760
  const height = 240
  const pad = { left: 44, right: 18, top: 18, bottom: 36 }
  const plotW = width - pad.left - pad.right
  const plotH = height - pad.top - pad.bottom
  const data = buckets || []
  const maxTotal = Math.max(0, ...data.map((item) => item.total || 0))
  const yMax = niceMax(maxTotal)
  const slot = data.length ? plotW / data.length : plotW
  const barW = Math.min(26, Math.max(4, slot * 0.56))
  const y = (value) => pad.top + plotH - (value / yMax) * plotH
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => Math.round(yMax * ratio))
  const labelStep = range === '7d' ? 1 : data.length > 12 ? 4 : 2

  if (!data.length) {
    return <div className="chart-empty">暂无趋势数据</div>
  }

  return (
    <div className="chart-wrap">
      <svg
        className="trend-svg"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="请求量趋势图"
      >
        {ticks.map((tick) => (
          <g key={tick}>
            <line
              x1={pad.left}
              x2={width - pad.right}
              y1={y(tick)}
              y2={y(tick)}
              className="chart-grid"
            />
            <text x={pad.left - 10} y={y(tick) + 4} textAnchor="end" className="chart-axis">
              {tick}
            </text>
          </g>
        ))}

        {data.map((item, index) => {
          const cx = pad.left + slot * index + slot / 2
          const x = cx - barW / 2
          const success = item.success || 0
          const failed = item.failed || 0
          const successH = (success / yMax) * plotH
          const failedH = (failed / yMax) * plotH
          const successY = pad.top + plotH - successH
          const failedY = successY - failedH
          const showLabel = index % labelStep === 0 || index === data.length - 1
          return (
            <g key={`${item.label}-${index}`}>
              <title>
                {`${item.label}：共 ${item.total} 次，成功 ${success}，失败 ${failed}${
                  item.success_rate === null ? '' : `，打码成功率 ${(item.success_rate * 100).toFixed(1)}%`
                }`}
              </title>
              {item.total === 0 && (
                <rect
                  x={x}
                  y={pad.top + plotH - 2}
                  width={barW}
                  height={2}
                  rx={1}
                  className="chart-bar-zero"
                />
              )}
              {success > 0 && (
                <rect
                  x={x}
                  y={successY}
                  width={barW}
                  height={Math.max(1, successH)}
                  rx={2}
                  className="chart-bar-success"
                />
              )}
              {failed > 0 && (
                <rect
                  x={x}
                  y={failedY}
                  width={barW}
                  height={Math.max(1, failedH)}
                  rx={2}
                  className="chart-bar-failed"
                />
              )}
              {showLabel && (
                <text
                  x={cx}
                  y={height - 12}
                  textAnchor="middle"
                  className="chart-axis"
                >
                  {item.label}
                </text>
              )}
            </g>
          )
        })}
        <line
          x1={pad.left}
          x2={width - pad.right}
          y1={pad.top + plotH}
          y2={pad.top + plotH}
          className="chart-baseline"
        />
      </svg>
      {maxTotal === 0 && <div className="chart-empty chart-empty-overlay">当前时间段暂无请求</div>}
    </div>
  )
}