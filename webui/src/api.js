const BASE = '/api/admin'

async function requestUrl(url, options = {}) {
  const { headers, ...rest } = options
  let res
  try {
    res = await fetch(url, {
      credentials: 'include',
      ...rest,
      headers: {
        ...(rest.body ? { 'Content-Type': 'application/json' } : {}),
        ...(headers || {}),
      },
    })
  } catch {
    throw new Error('无法连接服务端，请检查网络或服务状态')
  }
  let data = null
  try {
    data = await res.json()
  } catch {
    data = null
  }
  if (!res.ok || (data && data.ok === false)) {
    const error = new Error((data && data.error) || `请求失败（HTTP ${res.status}）`)
    error.status = res.status
    throw error
  }
  return data
}

function request(path, options = {}) {
  return requestUrl(BASE + path, options)
}

export const api = {
  me: () => request('/me'),
  login: (password) =>
    request('/login', { method: 'POST', body: JSON.stringify({ password }) }),
  logout: () => request('/logout', { method: 'POST' }),
  overview: () => request('/stats/overview'),
  timeseries: (range) => request(`/stats/timeseries?range=${encodeURIComponent(range)}`),
  keys: () => request('/keys'),
  settings: () => request('/settings'),
  updateSettings: (payload) =>
    request('/settings', { method: 'PUT', body: JSON.stringify(payload) }),
  runtimeSettings: () => request('/runtime-settings'),
  updateRuntimeSettings: (values) =>
    request('/runtime-settings', { method: 'PUT', body: JSON.stringify(values) }),
  resetRuntimeSetting: (key) =>
    request(`/runtime-settings/${encodeURIComponent(key)}`, { method: 'DELETE' }),
  restartService: () => request('/restart', { method: 'POST' }),
  createKey: (name) =>
    request('/keys', { method: 'POST', body: JSON.stringify({ name }) }),
  toggleKey: (id, enabled) =>
    request(`/keys/${id}/toggle`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),
  deleteKey: (id) => request(`/keys/${id}`, { method: 'DELETE' }),
  requests: (params = {}) => {
    const query = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value !== '' && value !== null && value !== undefined) {
        query.set(key, String(value))
      }
    })
    const suffix = query.toString()
    return request(`/requests${suffix ? `?${suffix}` : ''}`)
  },
}

export const publicApi = {
  status: () => requestUrl('/api/public/status'),
  apply: (name, purpose) =>
    requestUrl('/api/public/keys', {
      method: 'POST',
      body: JSON.stringify({ name, purpose }),
    }),
}
