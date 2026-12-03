/**
 * MonitoringDashboard API 响应归一化单测。
 */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  createEmptyMonitoringMetrics,
  normalizeMonitoringMetrics,
} from '../monitoringMetrics.js';

describe('monitoringMetrics', () => {
  it('空对象、数组和 null 都归一化为安全的空指标结构', () => {
    for (const payload of [null, undefined, [], {}, 'invalid']) {
      const metrics = normalizeMonitoringMetrics(payload);
      assert.equal(metrics.api.qps, 0);
      assert.equal(metrics.api.average_duration, 0);
      assert.equal(metrics.api.percentiles.p99, 0);
      assert.equal(metrics.resources.cpu.current, 0);
      assert.deepEqual(metrics.slow_requests, []);
      assert.deepEqual(metrics.alerts, []);
      assert.deepEqual(metrics.paths, []);
    }
  });

  it('将数字字符串和无效数值归一化为有限数字', () => {
    const metrics = normalizeMonitoringMetrics({
      api: { qps: '12.5', average_duration: '0.25', error_rate: 'bad', request_count: '8' },
      resources: { cpu: { current: '71.2', min: null, max: '100' } },
    });
    assert.equal(metrics.api.qps, 12.5);
    assert.equal(metrics.api.average_duration, 0.25);
    assert.equal(metrics.api.error_rate, 0);
    assert.equal(metrics.api.request_count, 8);
    assert.equal(metrics.resources.cpu.current, 71.2);
    assert.equal(metrics.resources.cpu.min, 0);
    assert.equal(metrics.resources.cpu.max, 100);
  });

  it('慢请求、告警和路径列表始终输出模板可安全读取的字段', () => {
    const metrics = normalizeMonitoringMetrics({
      slow_requests: [null, { method: 'POST', duration: '1.5', status_code: '503' }],
      alerts: [null, { level: 'CRITICAL', acknowledged: 1 }],
      paths: [null, { method: 'GET', request_count: '3', average_duration: '0.1' }],
    });
    assert.deepEqual(metrics.slow_requests[0], {
      method: 'GET', path: '-', status_code: 0, duration: 0, client_ip: '-', timestamp: null,
    });
    assert.equal(metrics.slow_requests[1].duration, 1.5);
    assert.equal(metrics.slow_requests[1].status_code, 503);
    assert.equal(metrics.alerts[0].level, 'info');
    assert.equal(metrics.alerts[0].rule_name, '-');
    assert.equal(metrics.alerts[1].acknowledged, true);
    assert.equal(metrics.paths[0].method, 'GET');
    assert.equal(metrics.paths[1].request_count, 3);
  });

  it('空指标工厂返回独立的数组和嵌套对象', () => {
    const first = createEmptyMonitoringMetrics();
    const second = createEmptyMonitoringMetrics();
    first.alerts.push({ level: 'info' });
    first.api.percentiles.p99 = 9;
    assert.deepEqual(second.alerts, []);
    assert.equal(second.api.percentiles.p99, 0);
  });
});
