/**
 * 路由角色访问策略的纯函数。
 *
 * 前端路由权限只负责阻止误入和改善导航体验；所有 API 仍必须由后端独立授权。
 */
export function hasPublisherAccess(userInfo = {}, isAdmin = false) {
  if (isAdmin) return true;
  return userInfo?.has_publisher === true
    || userInfo?.client?.has_publisher === true;
}

/**
 * 根据路由 meta 与已同步用户信息计算访问决策。
 *
 * @returns {{ allowed: boolean, reason: string | null }}
 */
export function evaluateRouteAccess(meta = {}, auth = {}) {
  const isAdmin = auth.isAdmin === true;
  const userInfo = auth.userInfo || {};

  if (meta.requiresAdmin && !isAdmin) {
    return { allowed: false, reason: 'admin_required' };
  }

  if (meta.requiresClientAccess && isAdmin) {
    return { allowed: false, reason: 'client_only' };
  }

  if (meta.requiresPublisher && !hasPublisherAccess(userInfo, isAdmin)) {
    return { allowed: false, reason: 'publisher_required' };
  }

  if (meta.requiresAdDataAccess && !isAdmin && hasPublisherAccess(userInfo, false)) {
    return { allowed: false, reason: 'ad_data_restricted' };
  }

  if (meta.requiresApiEnabled && !isAdmin && userInfo.api_enabled !== true) {
    return { allowed: false, reason: 'api_disabled' };
  }

  return { allowed: true, reason: null };
}
