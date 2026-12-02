/**
 * 组合式函数 - 第三方报表列表
 * @file composables/useThirdPartyReports.js
 */
import { ref, reactive, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { getThirdPartyReports, getThirdPartyReportStats } from '../api/third-party-report';
import { getCurrentMonthRange } from '../utils/thirdPartyReportFormat';
import { logger } from '../utils/logger';

/**
 * 第三方上报日志列表、统计与分页。
 */
/**
 * 组合式函数 - 第三方报表列表
 * @returns {Object} 响应式状态与业务操作方法
 */
export function useThirdPartyReports(authStore, router) {
  // logs 响应式状态
  const logs = ref([]);
  const loading = ref(false);
  // 统计数据
  const stats = ref(null);
  const pagination = reactive({
    page: 1,
    pageSize: 10,
    total: 0,
  });
  // 筛选表单字段
  const searchForm = reactive({
    source: '',
    adsid: '',
    event: '',
    status: '',
    identity_scope: '',
  });
  // dateRange 响应式状态
  const dateRange = ref(getCurrentMonthRange());
  // 仅允许最新查询写入列表/统计，防止快速筛选时旧响应覆盖新结果。
  let logsRequestSequence = 0;
  let statsRequestSequence = 0;

  const fetchStats = async () => {
    const requestSequence = ++statsRequestSequence;
    try {
      const params = {};
      if (dateRange.value?.length === 2) {
        params.start_date = dateRange.value[0];
        params.end_date = dateRange.value[1];
      }
      const response = await getThirdPartyReportStats(params);
      if (requestSequence === statsRequestSequence) {
        stats.value = response;
      }
    } catch (error) {
      if (requestSequence === statsRequestSequence) {
        logger.error('获取第三方上报统计失败:', error);
      }
    }
  };

  const fetchLogs = async () => {
    const requestSequence = ++logsRequestSequence;
    loading.value = true;
    try {
      if (!authStore.isAuthenticated) {
        if (requestSequence === logsRequestSequence) {
          ElMessage.warning('登录已过期，请重新登录');
          router.push('/login').catch(() => {
            window.location.href = '/login';
          });
        }
        return;
      }
      const params = {
        page: pagination.page,
        page_size: pagination.pageSize,
        ...(searchForm.source && { source: searchForm.source }),
        ...(searchForm.adsid && { adsid: searchForm.adsid }),
        ...(searchForm.event && { event: searchForm.event }),
        ...(searchForm.status && { status: searchForm.status }),
        ...(searchForm.identity_scope && { identity_scope: searchForm.identity_scope }),
        ...(dateRange.value?.length === 2 && {
          start_date: dateRange.value[0],
          end_date: dateRange.value[1],
        }),
      };
      const response = await getThirdPartyReports(params);
      if (requestSequence !== logsRequestSequence) return;
      logs.value = response.data || [];
      pagination.total = response.total || 0;
      await fetchStats();
    } catch (error) {
      if (requestSequence === logsRequestSequence) {
        logger.error('获取第三方上报日志失败:', error);
      }
    } finally {
      if (requestSequence === logsRequestSequence) {
        loading.value = false;
      }
    }
  };

  const resetFilter = () => {
    searchForm.source = '';
    searchForm.adsid = '';
    searchForm.event = '';
    searchForm.status = '';
    searchForm.identity_scope = '';
    dateRange.value = getCurrentMonthRange();
    const pageAlreadyReset = pagination.page === 1;
    pagination.page = 1;
    // 页码发生变化时交给分页 watcher 触发请求，避免重复加载两次。
    if (pageAlreadyReset) fetchLogs();
  };

  const bindPaginationWatch = (isInitializing) => {
    watch(
      () => [pagination.page, pagination.pageSize],
      ([newPage, newSize], [oldPage, oldSize]) => {
        if (isInitializing.value) {
          return;
        }
        if (newPage !== oldPage && newSize === oldSize) {
          fetchLogs();
        } else if (newSize !== oldSize) {
          if (pagination.page !== 1) {
            pagination.page = 1;
          } else {
            fetchLogs();
          }
        }
      },
      { flush: 'post' },
    );
  };

  return {
    logs,
    loading,
    stats,
    pagination,
    searchForm,
    dateRange,
    fetchLogs,
    fetchStats,
    resetFilter,
    bindPaginationWatch,
    getCurrentMonthRange,
  };
}
