/** CPS 中转管理 API；与 CPL 扣减 API 完全分离。 */
import { request } from '@/utils/api';
import { withCsrfMutate } from '@/utils/csrfMutate';

export function getCpsBindings(params = {}) {
  return request({ url: '/api/v1/cps/bindings', method: 'get', params });
}
export function getCpsBindingOptions(params = {}) {
  return request({ url: '/api/v1/cps/options', method: 'get', params }, { returnDataOnly: true });
}
export function createCpsBinding(data) {
  return withCsrfMutate(() => request({ url: '/api/v1/cps/bindings', method: 'post', data }, { returnDataOnly: true }));
}
export function updateCpsBinding(id, data) {
  return withCsrfMutate(() => request({ url: '/api/v1/cps/bindings/' + id, method: 'put', data }, { returnDataOnly: true }));
}
export function deleteCpsBinding(id) {
  return withCsrfMutate(() => request({ url: '/api/v1/cps/bindings/' + id, method: 'delete' }, { returnDataOnly: true }));
}


export function getCpsDecisions(params = {}) {
  return request({ url: '/api/v1/cps/decisions', method: 'get', params });
}
export function getCpsStats(params = {}) {
  return request({ url: '/api/v1/cps/stats', method: 'get', params });
}
export function getCpsForwardLogs(params = {}) {
  return request({ url: '/api/v1/cps/forward-logs', method: 'get', params });
}


export function getCpsUnknownDecisions(params = {}) {
  return request({ url: '/api/v1/cps/unknown-decisions', method: 'get', params });
}
export function reviewCpsDecision(id, data) {
  return withCsrfMutate(() => request({
    url: '/api/v1/cps/decisions/' + id + '/review',
    method: 'post',
    data
  }, { returnDataOnly: true }));
}
export function getCpsDecisionReviews(id) {
  return request({ url: '/api/v1/cps/decisions/' + id + '/reviews', method: 'get' });
}


export function createCpsRetryAttempt(decisionId, data) {
  return withCsrfMutate(() => request({
    url: '/api/v1/cps/decisions/' + decisionId + '/retry-attempts',
    method: 'post',
    data
  }));
}
export function getCpsRetryAttempts(decisionId) {
  return request({ url: '/api/v1/cps/decisions/' + decisionId + '/retry-attempts', method: 'get' });
}
export function approveCpsRetryAttempt(attemptId, data) {
  return withCsrfMutate(() => request({
    url: '/api/v1/cps/retry-attempts/' + attemptId + '/approve',
    method: 'post',
    data
  }, { returnDataOnly: true }));
}
export function rejectCpsRetryAttempt(attemptId, data) {
  return withCsrfMutate(() => request({
    url: '/api/v1/cps/retry-attempts/' + attemptId + '/reject',
    method: 'post',
    data
  }, { returnDataOnly: true }));
}
export function getCpsRetryAttemptAudits(attemptId) {
  return request({ url: '/api/v1/cps/retry-attempts/' + attemptId + '/audits', method: 'get' });
}


/** 查询指定上游最近的 CPS 入站 IP 白名单拒绝记录。 */
export function getCpsAdvertiserInboundIpDenials(advertiserId, params = {}) {
  return request({ url: `/api/v1/cps/advertisers/${advertiserId}/inbound-ip-denials`, method: 'get', params });
}
