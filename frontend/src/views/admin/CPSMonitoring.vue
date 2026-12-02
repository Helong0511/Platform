<template>
  <div class="cps-monitoring">
    <el-card>
      <template #header><strong>CPS 扣量统计与转发明细</strong></template>
      <div class="filters">
        <el-select v-model="filters.advertiser_id" clearable filterable placeholder="全部上游广告主">
          <el-option v-for="item in options.advertisers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="filters.publisher_id" clearable filterable placeholder="全部下游渠道">
          <el-option v-for="item in options.publishers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-input v-model="filters.currency" clearable maxlength="10" placeholder="币种，如 USD" class="currency-filter" @keyup.enter="refresh" />
        <el-date-picker v-model="dateRange" type="daterange" value-format="YYYY-MM-DD" start-placeholder="开始日期" end-placeholder="结束日期" />
        <el-button type="primary" @click="refresh">查询</el-button>
        <el-button @click="reset">重置</el-button>
      </div>
      <el-tabs v-model="activeTab" @tab-change="loadActiveTab">
        <el-tab-pane label="扣量统计" name="stats">
          <el-table v-loading="loading" :data="statsRows" stripe>
            <el-table-column prop="advertiser_id" label="广告主 ID" width="100" />
            <el-table-column prop="publisher_id" label="渠道 ID" width="100" />
            <el-table-column prop="currency" label="币种" width="90" />
            <el-table-column prop="currency_source" label="币种来源" min-width="160" />
            <el-table-column prop="decision" label="决策" width="130">
              <template #default="{ row }">{{ row.decision === 'volume_deducted' ? '扣量' : '转发' }}</template>
            </el-table-column>
            <el-table-column prop="forward_status" label="转发状态" width="120" />
            <el-table-column prop="event_count" label="事件数" width="100" />
            <el-table-column prop="original_amount" label="扣减前金额" min-width="130" />
            <el-table-column prop="deducted_amount" label="扣金额" min-width="120" />
            <el-table-column prop="final_amount" label="下游最终金额" min-width="140" />
          </el-table>
          <el-alert type="info" :closable="false" class="note">统计按广告主、渠道、币种、决策和转发状态分组；不同币种不会合并。</el-alert>
        </el-tab-pane>
        <el-tab-pane label="扣量决策明细" name="decisions">
          <el-table v-loading="loading" :data="decisionRows" stripe>
            <el-table-column prop="created_at" label="时间" min-width="170" />
            <el-table-column prop="conversion_id" label="上游转化 ID" min-width="160" />
            <el-table-column prop="advertiser_name" label="上游广告主" min-width="140" />
            <el-table-column prop="publisher_name" label="下游渠道" min-width="140" />
            <el-table-column label="决策" width="110">
              <template #default="{ row }">{{ row.decision === 'volume_deducted' ? '扣量' : '转发' }}</template>
            </el-table-column>
            <el-table-column prop="forward_status" label="转发状态" width="110" />
            <el-table-column prop="original_amount" label="扣减前" width="120" />
            <el-table-column prop="deducted_amount" label="扣金额" width="110" />
            <el-table-column prop="final_amount" label="最终金额" width="120" />
            <el-table-column prop="currency" label="币种" width="80" />
            <el-table-column prop="currency_source" label="币种来源" min-width="160" />
          </el-table>
          <div class="pagination">
            <el-pagination v-model:current-page="page" v-model:page-size="pageSize" :total="decisionTotal"
              :page-sizes="[20, 50, 100]" layout="total, sizes, prev, pager, next" @current-change="loadActiveTab" @size-change="loadActiveTab" />
          </div>
        </el-tab-pane>
        <el-tab-pane label="下游转发记录" name="logs">
          <el-table v-loading="loading" :data="logRows" stripe>
            <el-table-column prop="created_at" label="时间" min-width="170" />
            <el-table-column prop="conversion_id" label="转化 ID" min-width="150" />
            <el-table-column prop="advertiser_name" label="上游广告主" min-width="140" />
            <el-table-column prop="publisher_name" label="下游渠道" min-width="140" />
            <el-table-column label="结果" width="90">
              <template #default="{ row }"><el-tag :type="row.success ? 'success' : 'danger'">{{ row.success ? '成功' : '失败' }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="response_status" label="HTTP 状态" width="100" />
            <el-table-column prop="cps_decision" label="CPS 决策" width="110" />
            <el-table-column prop="cps_final_amount" label="下游金额" width="120" />
            <el-table-column prop="currency" label="币种" width="80" />
            <el-table-column prop="currency_source" label="币种来源" min-width="160" />
          </el-table>
          <div class="pagination">
            <el-pagination v-model:current-page="page" v-model:page-size="pageSize" :total="logTotal"
              :page-sizes="[20, 50, 100]" layout="total, sizes, prev, pager, next" @current-change="loadActiveTab" @size-change="loadActiveTab" />
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { getCpsBindingOptions, getCpsDecisions, getCpsStats, getCpsForwardLogs } from '@/api/cps';

const loading = ref(false);
const activeTab = ref('stats');
const options = reactive({ advertisers: [], publishers: [] });
const filters = reactive({ advertiser_id: undefined, publisher_id: undefined, currency: '' });
const dateRange = ref([]);
const page = ref(1);
const pageSize = ref(20);
const statsRows = ref([]);
const decisionRows = ref([]);
const decisionTotal = ref(0);
const logRows = ref([]);
const logTotal = ref(0);

function params() {
  return {
    advertiser_id: filters.advertiser_id,
    publisher_id: filters.publisher_id,
    currency: filters.currency.trim().toUpperCase() || undefined,
    start_date: dateRange.value?.[0] || undefined,
    end_date: dateRange.value?.[1] || undefined
  };
}
function responseBody(response) {
  return response?.data?.data ? response.data : response;
}
async function loadActiveTab() {
  loading.value = true;
  try {
    if (activeTab.value === 'stats') {
      const result = responseBody(await getCpsStats(params()));
      statsRows.value = result?.data || [];
    } else if (activeTab.value === 'decisions') {
      const result = responseBody(await getCpsDecisions({ ...params(), page: page.value, page_size: pageSize.value }));
      decisionRows.value = result?.data || [];
      decisionTotal.value = Number(result?.total || 0);
    } else {
      const result = responseBody(await getCpsForwardLogs({ ...params(), page: page.value, page_size: pageSize.value }));
      logRows.value = result?.data || [];
      logTotal.value = Number(result?.total || 0);
    }
  } catch (error) {
    ElMessage.error(error?.message || '加载 CPS 数据失败');
  } finally {
    loading.value = false;
  }
}
async function refresh() {
  page.value = 1;
  await loadActiveTab();
}
function reset() {
  filters.advertiser_id = undefined;
  filters.publisher_id = undefined;
  filters.currency = '';
  dateRange.value = [];
  page.value = 1;
  loadActiveTab();
}
onMounted(async () => {
  try {
    const result = await getCpsBindingOptions();
    options.advertisers = result?.advertisers || [];
    options.publishers = result?.publishers || [];
  } catch (error) {
    ElMessage.error(error?.message || '加载上下游选项失败');
  }
  await loadActiveTab();
});
</script>

<style scoped>
.filters { display:flex; flex-wrap:wrap; gap:10px; margin-bottom:16px; }
.filters .el-select { width:220px; }
.currency-filter { width:150px; }
.pagination { display:flex; justify-content:flex-end; margin-top:18px; }
.note { margin-top:16px; }
</style>
