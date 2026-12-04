<template>
  <div class="cps-binding-management">
    <el-card>
      <template #header>
        <div class="header">
          <strong>CPS 上下游绑定与扣量配置</strong>
          <el-button type="primary" @click="openCreate">新增绑定</el-button>
        </div>
      </template>
      <el-alert type="info" :closable="false" show-icon class="notice">
        CPS 规则按“广告主 + 渠道”配对独立生效。一个广告主可绑定多个渠道，一个渠道也可绑定多个广告主。
        CPS 仅控制对应下游转发，不修改上游原始回调金额，也不影响 CPL 扣减配置。
      </el-alert>
      <div class="filters">
        <el-select v-model="filters.advertiser_id" clearable filterable remote :remote-method="searchAdvertisers" :loading="optionsLoading.advertisers" placeholder="全部上游广告主" @change="applyFilters">
          <el-option v-for="item in options.advertisers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="filters.publisher_id" clearable filterable remote :remote-method="searchPublishers" :loading="optionsLoading.publishers" placeholder="全部下游渠道" @change="applyFilters">
          <el-option v-for="item in options.publishers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="filters.is_active" clearable placeholder="全部状态" @change="applyFilters">
          <el-option label="启用" :value="true" />
          <el-option label="停用" :value="false" />
        </el-select>
        <el-button @click="reset">重置</el-button>
      </div>
      <el-table v-loading="loading" :data="rows" row-key="id" stripe empty-text="暂无 CPS 绑定记录">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="advertiser_name" label="上游广告主" min-width="150" />
        <el-table-column prop="publisher_name" label="下游渠道" min-width="150" />
        <el-table-column label="扣量" width="130">
          <template #default="{ row }">{{ row.enable_volume_deduction ? (Number(row.volume_deduction_ratio) * 100).toFixed(2) + '%' : '关闭' }}</template>
        </el-table-column>
        <el-table-column label="扣金额" width="130">
          <template #default="{ row }">{{ row.enable_amount_deduction ? (Number(row.amount_deduction_ratio) * 100).toFixed(2) + '%' : '关闭' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }"><el-tag :type="row.is_active ? 'success' : 'info'">{{ row.is_active ? '启用' : '停用' }}</el-tag></template>
        </el-table-column>
        <el-table-column label="操作" width="190" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="pagination">
        <el-pagination v-model:current-page="page" v-model:page-size="pageSize" :total="total"
          :page-sizes="[20, 50, 100]" layout="total, sizes, prev, pager, next"
          @current-change="load" @size-change="handlePageSizeChange" />
      </div>
    </el-card>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑 CPS 绑定' : '新增 CPS 绑定'" width="560px" destroy-on-close>
      <el-form :model="form" label-width="130px">
        <el-form-item label="上游广告主" required>
          <el-select v-model="form.advertiser_id" :disabled="Boolean(editingId)" filterable remote :remote-method="searchAdvertisers" :loading="optionsLoading.advertisers" style="width:100%">
            <el-option v-for="item in options.advertisers" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="下游渠道" required>
          <el-select v-model="form.publisher_id" :disabled="Boolean(editingId)" filterable remote :remote-method="searchPublishers" :loading="optionsLoading.publishers" style="width:100%">
            <el-option v-for="item in options.publishers" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="启用绑定"><el-switch v-model="form.is_active" /></el-form-item>
        <el-divider content-position="left">扣量规则</el-divider>
        <el-form-item label="启用扣量"><el-switch v-model="form.enable_volume_deduction" /></el-form-item>
        <el-form-item label="扣量比例">
          <el-input-number v-model="form.volume_deduction_ratio" :min="0" :max="1" :step="0.000001" :precision="6" />
          <span class="unit">0–1（例如 0.10 = 10%）</span>
        </el-form-item>
        <el-divider content-position="left">扣金额规则</el-divider>
        <el-form-item label="启用扣金额"><el-switch v-model="form.enable_amount_deduction" /></el-form-item>
        <el-form-item label="扣金额比例">
          <el-input-number v-model="form.amount_deduction_ratio" :min="0" :max="1" :step="0.000001" :precision="6" />
          <span class="unit">0–1（例如 0.15 = 15%）</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { getCpsBindings, getCpsBindingOptions, createCpsBinding, updateCpsBinding, deleteCpsBinding } from '@/api/cps';

const loading = ref(false);
const saving = ref(false);
const rows = ref([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const options = reactive({ advertisers: [], publishers: [] });
const optionsLoading = reactive({ advertisers: false, publishers: false });
const filters = reactive({ advertiser_id: undefined, publisher_id: undefined, is_active: undefined });
const dialogVisible = ref(false);
const editingId = ref(null);
const emptyForm = () => ({
  advertiser_id: undefined, publisher_id: undefined, is_active: true,
  enable_volume_deduction: false, volume_deduction_ratio: 0,
  enable_amount_deduction: false, amount_deduction_ratio: 0
});
const form = reactive(emptyForm());
let loadSequence = 0;
let advertiserSearchSequence = 0;
let publisherSearchSequence = 0;

function unwrap(result) {
  return result?.data?.data ?? result?.data ?? result ?? {};
}
async function load() {
  const requestSequence = ++loadSequence;
  loading.value = true;
  try {
    const response = await getCpsBindings({ ...filters, page: page.value, page_size: pageSize.value });
    if (requestSequence !== loadSequence) return;
    const result = response?.data?.data ? response.data : response;
    rows.value = Array.isArray(result?.data) ? result.data : (Array.isArray(result) ? result : []);
    total.value = Number(result?.total || 0);
    // 删除最后一页最后一条记录后，自动回到仍然存在的最后一页。
    const lastPage = Math.max(1, Math.ceil(total.value / pageSize.value));
    if (page.value > lastPage) {
      page.value = lastPage;
      await load();
    }
  } catch (error) {
    if (requestSequence === loadSequence) {
      ElMessage.error(error?.message || '加载 CPS 绑定失败');
    }
  } finally {
    if (requestSequence === loadSequence) loading.value = false;
  }
}
function handlePageSizeChange() {
  page.value = 1;
  load();
}
function applyFilters() {
  // 筛选条件改变后回到第一页，避免旧页码超出新结果集而误显示空表。
  page.value = 1;
  load();
}
function mergeOptions(existing, incoming, selectedIds = []) {
  const merged = new Map();
  for (const item of incoming || []) {
    if (item?.id != null) merged.set(item.id, item);
  }
  // 只保留本次远程搜索结果和当前已选项，避免旧关键词结果累积成超大下拉列表。
  for (const selectedId of selectedIds) {
    if (selectedId == null || merged.has(selectedId)) continue;
    const selected = (existing || []).find(item => item.id === selectedId);
    if (selected) merged.set(selected.id, selected);
  }
  return Array.from(merged.values());
}
async function loadOptions() {
  try {
    const result = unwrap(await getCpsBindingOptions({ limit: 100 }));
    options.advertisers = mergeOptions(options.advertisers, result.advertisers || [], [filters.advertiser_id, form.advertiser_id]);
    options.publishers = mergeOptions(options.publishers, result.publishers || [], [filters.publisher_id, form.publisher_id]);
  } catch (error) {
    ElMessage.error(error?.message || '加载上下游列表失败');
  }
}
async function searchOptions(kind, keyword = '') {
  const isAdvertiser = kind === 'advertisers';
  const sequence = isAdvertiser ? ++advertiserSearchSequence : ++publisherSearchSequence;
  const sequenceIsCurrent = () => sequence === (isAdvertiser ? advertiserSearchSequence : publisherSearchSequence);
  optionsLoading[kind] = true;
  try {
    const params = { limit: 100 };
    if (isAdvertiser) params.advertiser_keyword = keyword;
    else params.publisher_keyword = keyword;
    const result = unwrap(await getCpsBindingOptions(params));
    if (!sequenceIsCurrent()) return;
    const selectedIds = isAdvertiser
      ? [filters.advertiser_id, form.advertiser_id]
      : [filters.publisher_id, form.publisher_id];
    options[kind] = mergeOptions(options[kind], result[kind] || [], selectedIds);
  } catch (error) {
    if (sequenceIsCurrent()) ElMessage.error(error?.message || '搜索上下游失败');
  } finally {
    if (sequenceIsCurrent()) optionsLoading[kind] = false;
  }
}
function searchAdvertisers(keyword) {
  return searchOptions('advertisers', keyword);
}
function searchPublishers(keyword) {
  return searchOptions('publishers', keyword);
}
function reset() {
  filters.advertiser_id = undefined;
  filters.publisher_id = undefined;
  filters.is_active = undefined;
  applyFilters();
}
function openCreate() {
  editingId.value = null;
  Object.assign(form, emptyForm());
  dialogVisible.value = true;
}
function openEdit(row) {
  editingId.value = row.id;
  options.advertisers = mergeOptions(
    options.advertisers,
    [{ id: row.advertiser_id, name: row.advertiser_name }],
    [filters.advertiser_id, row.advertiser_id]
  );
  options.publishers = mergeOptions(
    options.publishers,
    [{ id: row.publisher_id, name: row.publisher_name }],
    [filters.publisher_id, row.publisher_id]
  );
  Object.assign(form, {
    advertiser_id: row.advertiser_id, publisher_id: row.publisher_id,
    is_active: row.is_active, enable_volume_deduction: row.enable_volume_deduction,
    volume_deduction_ratio: Number(row.volume_deduction_ratio || 0),
    enable_amount_deduction: row.enable_amount_deduction,
    amount_deduction_ratio: Number(row.amount_deduction_ratio || 0)
  });
  dialogVisible.value = true;
}
async function save() {
  if (saving.value) return;
  if (!editingId.value && (!form.advertiser_id || !form.publisher_id)) {
    ElMessage.warning('请选择上游广告主和下游渠道');
    return;
  }
  saving.value = true;
  try {
    const payload = {
      is_active: form.is_active,
      enable_volume_deduction: form.enable_volume_deduction,
      volume_deduction_ratio: form.volume_deduction_ratio,
      enable_amount_deduction: form.enable_amount_deduction,
      amount_deduction_ratio: form.amount_deduction_ratio
    };
    if (editingId.value) await updateCpsBinding(editingId.value, payload);
    else await createCpsBinding({ ...payload, advertiser_id: form.advertiser_id, publisher_id: form.publisher_id });
    ElMessage.success('保存成功');
    dialogVisible.value = false;
    await load();
  } catch (error) {
    ElMessage.error(error?.message || '保存失败');
  } finally {
    saving.value = false;
  }
}
async function remove(row) {
  try {
    await ElMessageBox.confirm('删除该上下游绑定？历史 CPS 决策记录会保留。', '确认删除', { type: 'warning' });
    await deleteCpsBinding(row.id);
    ElMessage.success('已删除');
    await load();
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(error?.message || '删除失败');
  }
}
onMounted(async () => {
  await Promise.all([loadOptions(), load()]);
});
</script>

<style scoped>
.header { display:flex; align-items:center; justify-content:space-between; gap:16px; }
.notice { margin-bottom:18px; line-height:1.7; }
.filters { display:flex; flex-wrap:wrap; gap:10px; margin:16px 0; }
.filters .el-select { width:220px; }
.pagination { display:flex; justify-content:flex-end; margin-top:18px; }
.unit { margin-left:10px; color:var(--el-text-color-secondary); font-size:12px; }
</style>
