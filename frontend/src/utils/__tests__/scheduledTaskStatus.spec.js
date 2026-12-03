/**
 * 定时任务状态归一化单测（Node.js 内置测试运行器，无额外依赖）。
 */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  isTaskRunning,
  normalizeScheduledTaskRow,
  toBoolFlag,
} from '../scheduledTaskStatus.js';

describe('scheduledTaskStatus', () => {
  it('toBoolFlag 识别常见真值', () => {
    for (const value of [true, 1, '1', 'true']) {
      assert.equal(toBoolFlag(value), true);
    }
  });

  it('toBoolFlag 识别常见假值', () => {
    for (const value of [false, 0, '0', 'false', null, undefined]) {
      assert.equal(toBoolFlag(value), false);
    }
  });

  it('isTaskRunning 依赖归一化后的 is_running', () => {
    assert.equal(isTaskRunning({ is_running: 1 }), true);
    assert.equal(isTaskRunning({ is_running: 0 }), false);
  });

  it('normalizeScheduledTaskRow 输出布尔字段', () => {
    const row = normalizeScheduledTaskRow({
      task_name: 'demo',
      is_running: 1,
      is_active: 'true',
    });
    assert.equal(row.is_running, true);
    assert.equal(row.is_active, true);
  });
});
