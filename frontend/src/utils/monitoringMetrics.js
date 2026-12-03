/**
 * 监控指标响应归一化。
 *
 * 后端或缓存返回缺字段、空数组/空对象时，统一补齐模板所需结构，避免监控页首屏崩溃。
 */
const toFiniteNumber = (value) => {
  const number = Number(value)
  return Number.isFinite(number) ? number : 0
}

const normalizeResourceMetrics = (value) => {
  const resource = value && typeof value === 'object' && !Array.isArray(value) ? value : {}
  return {
    current: toFiniteNumber(resource.current),
    min: toFiniteNumber(resource.min),
    max: toFiniteNumber(resource.max),
  }
}

export const createEmptyMonitoringMetrics = () => ({
  api: {
    qps: 0,
    average_duration: 0,
    error_rate: 0,
    request_count: 0,
    percentiles: { p50: 0, p90: 0, p95: 0, p99: 0 },
  },
  paths: [],
  slow_requests: [],
  resources: {
    cpu: normalizeResourceMetrics(),
    memory: normalizeResourceMetrics(),
    disk: normalizeResourceMetrics(),
    logs: {},
  },
  alerts: [],
})

export const normalizeMonitoringMetrics = (payload) => {
  const source = payload && typeof payload === 'object' && !Array.isArray(payload)
    ? payload
    : {}
  const api = source.api && typeof source.api === 'object' && !Array.isArray(source.api)
    ? source.api
    : {}
  const percentiles = api.percentiles && typeof api.percentiles === 'object'
    ? api.percentiles
    : {}
  const resources = source.resources && typeof source.resources === 'object'
    ? source.resources
    : {}

  return {
    api: {
      qps: toFiniteNumber(api.qps),
      average_duration: toFiniteNumber(api.average_duration),
      error_rate: toFiniteNumber(api.error_rate),
      request_count: toFiniteNumber(api.request_count),
      percentiles: {
        p50: toFiniteNumber(percentiles.p50),
        p90: toFiniteNumber(percentiles.p90),
        p95: toFiniteNumber(percentiles.p95),
        p99: toFiniteNumber(percentiles.p99),
      },
    },
    resources: {
      cpu: normalizeResourceMetrics(resources.cpu),
      memory: normalizeResourceMetrics(resources.memory),
      disk: normalizeResourceMetrics(resources.disk),
      logs: resources.logs && typeof resources.logs === 'object' ? resources.logs : {},
    },
    slow_requests: Array.isArray(source.slow_requests)
      ? source.slow_requests.map((request) => ({
        ...request,
        method: String(request?.method || 'GET'),
        path: String(request?.path || '-'),
        status_code: toFiniteNumber(request?.status_code),
        duration: toFiniteNumber(request?.duration),
        client_ip: String(request?.client_ip || '-'),
        timestamp: request?.timestamp || null,
      }))
      : [],
    alerts: Array.isArray(source.alerts)
      ? source.alerts.map((alert) => ({
        ...alert,
        level: String(alert?.level || 'info'),
        acknowledged: Boolean(alert?.acknowledged),
        rule_name: String(alert?.rule_name || '-'),
        description: String(alert?.description || '-'),
      }))
      : [],
    paths: Array.isArray(source.paths)
      ? source.paths.map((path) => ({
        ...path,
        method: String(path?.method || 'GET'),
        path: String(path?.path || '-'),
        request_count: toFiniteNumber(path?.request_count),
        average_duration: toFiniteNumber(path?.average_duration),
        error_rate: toFiniteNumber(path?.error_rate),
        slow_request_count: toFiniteNumber(path?.slow_request_count),
      }))
      : [],
  }
}
