/**
 * 前端路由角色/功能访问策略矩阵。
 * 前端策略仅控制路由体验；后端 API 授权必须独立执行。
 */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { evaluateRouteAccess, hasPublisherAccess } from '../../router/routeAccessPolicy.js';

const admin = {
  isAuthenticated: true,
  isAdmin: true,
  userInfo: { role: 'admin' },
};

const ordinaryClient = {
  isAuthenticated: true,
  isAdmin: false,
  userInfo: { role: 'client', has_publisher: false, api_enabled: false },
};

const publisherClient = {
  isAuthenticated: true,
  isAdmin: false,
  userInfo: { role: 'client', has_publisher: true, api_enabled: true },
};

describe('routeAccessPolicy', () => {
  it('管理员可访问管理员、Publisher、广告数据和 API 文档路由', () => {
    for (const meta of [
      { requiresAdmin: true },
      { requiresPublisher: true },
      { requiresAdDataAccess: true },
      { requiresApiEnabled: true },
    ]) {
      assert.deepEqual(evaluateRouteAccess(meta, admin), {
        allowed: true,
        reason: null,
      });
    }
  });

  it('普通客户不能访问管理员、Publisher 或未开启的 API 文档路由', () => {
    assert.equal(evaluateRouteAccess({ requiresAdmin: true }, ordinaryClient).reason, 'admin_required');
    assert.equal(evaluateRouteAccess({ requiresPublisher: true }, ordinaryClient).reason, 'publisher_required');
    assert.equal(evaluateRouteAccess({ requiresApiEnabled: true }, ordinaryClient).reason, 'api_disabled');
  });

  it('普通客户可访问客户专属页和普通广告数据页，但不能访问管理员页', () => {
    assert.equal(evaluateRouteAccess({ requiresClientAccess: true }, ordinaryClient).allowed, true);
    assert.equal(evaluateRouteAccess({ requiresAdDataAccess: true }, ordinaryClient).allowed, true);
    assert.equal(evaluateRouteAccess({ requiresAdmin: true }, ordinaryClient).allowed, false);
  });

  it('关联 Publisher 的客户可访问 Publisher 功能，但不能访问广告数据页面', () => {
    assert.equal(hasPublisherAccess(publisherClient.userInfo), true);
    assert.equal(evaluateRouteAccess({ requiresPublisher: true }, publisherClient).allowed, true);
    assert.equal(evaluateRouteAccess({ requiresAdDataAccess: true }, publisherClient).reason, 'ad_data_restricted');
    assert.equal(evaluateRouteAccess({ requiresApiEnabled: true }, publisherClient).allowed, true);
  });

  it('Publisher 关联信息也支持 client.has_publisher 兼容字段', () => {
    assert.equal(hasPublisherAccess({ client: { has_publisher: true } }), true);
    assert.equal(
      evaluateRouteAccess(
        { requiresPublisher: true },
        { isAdmin: false, userInfo: { client: { has_publisher: true } } },
      ).allowed,
      true,
    );
  });

  it('管理员不应进入客户专属页面', () => {
    assert.equal(evaluateRouteAccess({ requiresClientAccess: true }, admin).reason, 'client_only');
  });

  it('Publisher 关联字段使用严格布尔值，API enabled 保持历史 truthy 兼容', () => {
    const compatibilityClient = {
      isAdmin: false,
      userInfo: { has_publisher: 'true', api_enabled: 1 },
    };
    assert.equal(hasPublisherAccess(compatibilityClient.userInfo), false);
    assert.equal(evaluateRouteAccess({ requiresPublisher: true }, compatibilityClient).allowed, false);
    assert.equal(evaluateRouteAccess({ requiresApiEnabled: true }, compatibilityClient).allowed, true);
    assert.equal(
      evaluateRouteAccess(
        { requiresApiEnabled: true },
        { isAdmin: false, userInfo: { api_enabled: 0 } },
      ).allowed,
      false,
    );
  });

  it('无角色要求的路由保持可访问', () => {
    assert.deepEqual(evaluateRouteAccess({}, { isAuthenticated: false }), {
      allowed: true,
      reason: null,
    });
  });
});
