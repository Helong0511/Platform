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
      <el-tabs v-model="activeTab" @tab-change="handleTabChange">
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
              :page-sizes="[20, 50, 100]" layout="total, sizes, prev, pager, next" @current-change="loadActiveTab" @size-change="handlePageSizeChange" />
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

        <el-tab-pane label="未知投递核对" name="unknown">
          <el-alert type="warning" :closable="false" class="note"
            title="未知结果不会自动重发。只有取得下游证据并由管理员核对后，才能确认已送达；确认未送达仍需后续受控补发流程。" />
          <el-table v-loading="loading" :data="unknownRows" stripe>
            <el-table-column prop="created_at" label="发生时间" min-width="170" />
            <el-table-column prop="conversion_id" label="转化 ID" min-width="160" />
            <el-table-column prop="platform" label="平台" min-width="110" />
            <el-table-column prop="event_name" label="事件" min-width="100" />
            <el-table-column prop="advertiser_id" label="广告主 ID" width="100" />
            <el-table-column prop="publisher_id" label="渠道 ID" width="100" />
            <el-table-column label="金额" min-width="130">
              <template #default="{ row }">{{ row.final_amount }} {{ row.currency }}</template>
            </el-table-column>
            <el-table-column label="操作" width="190" fixed="right">
              <template #default="{ row }">
                <el-button size="small" type="primary" @click="openReview(row)">人工核对</el-button>
                <el-button size="small" @click="openReviewHistory(row)">历史</el-button>
              </template>
            </el-table-column>
          </el-table>
          <div class="pagination">
            <el-pagination v-model:current-page="unknownPage" v-model:page-size="unknownPageSize"
              :total="unknownTotal" :page-sizes="[20, 50, 100]"
              layout="total, sizes, prev, pager, next"
              @current-change="loadActiveTab" @size-change="loadActiveTab" />
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <el-dialog v-model="reviewDialogVisible" title="CPS 未知投递结果人工核对" width="560px">
      <el-alert type="warning" :closable="false" class="note"
        title="请先在下游系统核实该转化。确认未送达不会自动重发，避免重复结算。" />
      <el-form label-width="110px" class="review-form">
        <el-form-item label="转化 ID">
          <el-input :model-value="selectedDecision?.conversion_id || ''" disabled />
        </el-form-item>
        <el-form-item label="核对结论" required>
          <el-select v-model="reviewForm.outcome" placeholder="请选择有证据支持的结论" class="full-width">
            <el-option label="确认下游已送达" value="confirmed_delivered" />
            <el-option label="确认下游未送达" value="confirmed_not_delivered" />
            <el-option label="证据不足，暂无法确认" value="inconclusive" />
          </el-select>
        </el-form-item>
        <el-form-item label="处理理由" required>
          <el-input v-model="reviewForm.reason" type="textarea" :rows="3" maxlength="1000" show-word-limit />
        </el-form-item>
        <el-form-item label="证据引用" required>
          <el-input v-model="reviewForm.evidence_reference" maxlength="500"
            placeholder="下游请求日志 ID、工单号或可审计的证据定位" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="reviewDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="reviewSubmitting" @click="submitReview">提交核对</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="historyDialogVisible" title="人工核对历史" width="680px">
      <el-table v-loading="historyLoading" :data="reviewHistory" stripe>
        <el-table-column prop="created_at" label="时间" min-width="170" />
        <el-table-column prop="actor_user_id" label="操作人 ID" width="100" />
        <el-table-column prop="outcome" label="结论" min-width="170" />
        <el-table-column prop="reason" label="理由" min-width="180" />
        <el-table-column prop="evidence_reference" label="证据引用" min-width="170" />
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { getCpsBindingOptions, getCpsDecisions, getCpsStats, getCpsForwardLogs, getCpsUnknownDecisions, reviewCpsDecision, getCpsDecisionReviews } from '@/api/cps';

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
const unknownRows = ref([]);
const unknownTotal = ref(0);
const unknownPage = ref(1);
const unknownPageSize = ref(20);
const reviewDialogVisible = ref(false);
const reviewSubmitting = ref(false);
const selectedDecision = ref(null);
const reviewForm = reactive({ outcome: '', reason: '', evidence_reference: '' });
const historyDialogVisible = ref(false);
const historyLoading = ref(false);
const reviewHistory = ref([]);
// 防止快速切换核对记录时，旧请求覆盖当前选中的记录。
let reviewHistoryRequestSequence = 0;
// 为并发筛选/分页请求分配序号，避免较早的慢请求覆盖最新查询结果。
let activeLoadSequence = 0;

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
  const requestSequence = ++activeLoadSequence;
  loading.value = true;
  try {
    if (activeTab.value === 'stats') {
      const result = responseBody(await getCpsStats(params()));
      if (requestSequence !== activeLoadSequence) return;
      statsRows.value = result?.data || [];
    } else if (activeTab.value === 'decisions') {
      const result = responseBody(await getCpsDecisions({ ...params(), page: page.value, page_size: pageSize.value }));
      if (requestSequence !== activeLoadSequence) return;
      decisionRows.value = result?.data || [];
      decisionTotal.value = Number(result?.total || 0);
    } else if (activeTab.value === 'logs') {
      const result = responseBody(await getCpsForwardLogs({ ...params(), page: page.value, page_size: pageSize.value }));
      if (requestSequence !== activeLoadSequence) return;
      logRows.value = result?.data || [];
      logTotal.value = Number(result?.total || 0);
    } else {
      const result = responseBody(await getCpsUnknownDecisions({
        ...params(),
        page: unknownPage.value,
        page_size: unknownPageSize.value
      }));
      if (requestSequence !== activeLoadSequence) return;
      unknownRows.value = result?.data || [];
      unknownTotal.value = Number(result?.total || 0);
    }
  } catch (error) {
    // 过期请求的错误不应覆盖当前查询的反馈。
    if (requestSequence === activeLoadSequence) {
      ElMessage.error(error?.message || '加载 CPS 数据失败');
    }
  } finally {
    if (requestSequence === activeLoadSequence) loading.value = false;
  }
}
async function handleTabChange() {
  // 不同 Tab 的数据量不同，切换时回到第一页，避免沿用其他 Tab 的页码。
  page.value = 1;
  unknownPage.value = 1;
  loadActiveTab();
}
function handlePageSizeChange() {
  if (activeTab.value === 'unknown') unknownPage.value = 1;
  else page.value = 1;
  loadActiveTab();
}
function refresh() {
  page.value = 1;
  unknownPage.value = 1;
  await loadActiveTab();
}
function openReview(row) {
  selectedDecision.value = row;
  reviewForm.outcome = '';
  reviewForm.reason = '';
  reviewForm.evidence_reference = '';
  reviewDialogVisible.value = true;
}
async function submitReview() {
  if (reviewSubmitting.value) return;
  if (!selectedDecision.value || !reviewForm.outcome
      || reviewForm.reason.trim().length < 5
      || reviewForm.evidence_reference.trim().length < 8) {
    ElMessage.warning('请填写核对结论、至少 5 个字符的理由和有效证据引用');
    return;
  }
  reviewSubmitting.value = true;
  try {
    await reviewCpsDecision(selectedDecision.value.id, {
      outcome: reviewForm.outcome,
      reason: reviewForm.reason.trim(),
      evidence_reference: reviewForm.evidence_reference.trim()
    });
    ElMessage.success('人工核对记录已保存');
    reviewDialogVisible.value = false;
    await loadActiveTab();
  } catch (error) {
    ElMessage.error(error?.message || '提交人工核对失败');
  } finally {
    reviewSubmitting.value = false;
  }
}
async function openReviewHistory(row) {
  const requestSequence = ++reviewHistoryRequestSequence;
  historyDialogVisible.value = true;
  historyLoading.value = true;
  reviewHistory.value = [];
  try {
    const result = responseBody(await getCpsDecisionReviews(row.id));
    if (requestSequence !== reviewHistoryRequestSequence) return;
    reviewHistory.value = result?.data || [];
  } catch (error) {
    if (requestSequence === reviewHistoryRequestSequence) {
      ElMessage.error(error?.message || '加载核对历史失败');
    }
  } finally {
    if (requestSequence === reviewHistoryRequestSequence) {
      historyLoading.value = false;
    }
  }
}
function reset() {
  filters.advertiser_id = undefined;
  filters.publisher_id = undefined;
  filters.currency = '';
  dateRange.value = [];
  page.value = 1;
  unknownPage.value = 1;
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
.review-form { margin-top:16px; }
.full-width { width:100%; }
</style>
