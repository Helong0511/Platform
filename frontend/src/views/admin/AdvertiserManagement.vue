<!--
  管理端 - 广告主（上游）管理
  @file views/admin/AdvertiserManagement.vue
-->
<template>
  <!-- 页面主模板 -->
<div class="advertiser-management">
    <el-card class="page-card">
      <!-- 卡片标题栏 -->
    <template #header>
        <div class="card-header">
          <div class="header-left">
            <el-icon class="header-icon"><User /></el-icon>
            <span class="header-title">广告主管理</span>
          </div>
          <div class="header-right">
            <el-button 
              type="link" 
              :icon="Setting" 
              @click="columnSettingVisible = true"
              style="margin-right: 10px;"
            >
              列设置
            </el-button>
            <el-button type="primary" :icon="Plus" @click="handleAdd">添加广告主</el-button>
          </div>
        </div>
      </template>

      <!-- 搜索栏 -->
      <div class="search-bar">
        <el-input
          v-model="searchKeyword"
          placeholder="搜索广告主名称或ID"
          clearable
          style="width: 300px;"
          @clear="handleSearch"
          @keyup.enter="handleSearch"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <el-select
          v-model="filterActive"
          placeholder="请选择激活状态"
          clearable
          style="width: 160px; margin-left: 10px; min-width: 160px;"
          @change="handleSearch"
        >
          <el-option label="全部" :value="null" />
          <el-option label="激活" :value="true" />
          <el-option label="禁用" :value="false" />
        </el-select>
        <el-button type="primary" :icon="Search" @click="handleSearch" style="margin-left: 10px;">搜索</el-button>
        <el-button :icon="Refresh" @click="handleReset">重置</el-button>
      </div>

      <!-- 表格 -->
      <div class="table-wrapper">
        <el-table
          v-loading="loading"
          :data="tableData"
          row-key="id"
          empty-text="暂无广告主记录"
          stripe
          style="width: 100%; margin-top: 20px;"
        >
        <el-table-column v-if="columnVisibility.id" prop="id" label="广告主ID" width="150" align="center" />
        <el-table-column v-if="columnVisibility.advertiser_name" prop="advertiser_name" label="广告主名称" min-width="120" show-overflow-tooltip />
        <el-table-column v-if="columnVisibility.advertiser_params" prop="advertiser_params" label="广告主参数" min-width="150" show-overflow-tooltip>
          <template #default="scope">
            <span v-if="scope.row.advertiser_params">{{ scope.row.advertiser_params }}</span>
            <span v-else style="color: #999;">-</span>
          </template>
        </el-table-column>
        <el-table-column v-if="columnVisibility.mobile" prop="mobile" label="手机号" width="80" show-overflow-tooltip />
        <el-table-column v-if="columnVisibility.email" prop="email" label="邮箱" min-width="100" show-overflow-tooltip />
        <el-table-column v-if="columnVisibility.is_active" prop="is_active" label="状态" width="120" align="center">
          <template #default="scope">
            <el-switch
              v-model="scope.row.is_active"
              @change="handleToggleActive(scope.row)"
              :active-text="scope.row.is_active ? '激活' : ''"
              :inactive-text="!scope.row.is_active ? '禁用' : ''"
              aria-label="切换状态"
            />
          </template>
        </el-table-column>
        <el-table-column v-if="columnVisibility.created_at" prop="created_at" label="创建时间" width="180">
          <template #default="scope">
            {{ formatDate(scope.row.created_at) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="270" fixed="right">
          <template #default="scope">
            <el-button type="info" link @click="openCpsIpDenials(scope.row)">安全记录</el-button>
            <el-button type="primary" link :icon="Edit" @click="handleEdit(scope.row)">编辑</el-button>
            <el-button type="danger" link :icon="Delete" @click="handleDelete(scope.row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      </div>

      <!-- 分页 -->
      <div class="pagination-container">
        <el-pagination
          v-model:current-page="pagination.page"
          v-model:page-size="pagination.pageSize"
          :total="pagination.total"
          :page-sizes="[10, 20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="handleSizeChange"
          @current-change="handlePageChange"
        />
      </div>
    </el-card>

    <!-- 列设置对话框 -->
    <el-dialog
      v-model="columnSettingVisible"
      title="列显示设置"
      width="400px"
      @close="saveColumnVisibility"
    >
      <el-checkbox-group v-model="columnVisibilityArray">
        <el-checkbox label="id" :disabled="true">广告主ID（固定显示）</el-checkbox>
        <el-checkbox label="advertiser_name" :disabled="true">广告主名称（固定显示）</el-checkbox>
        <el-checkbox label="advertiser_params">广告主参数</el-checkbox>
        <el-checkbox label="mobile">手机号</el-checkbox>
        <el-checkbox label="email">邮箱</el-checkbox>
        <el-checkbox label="is_active">状态</el-checkbox>
        <el-checkbox label="created_at">创建时间</el-checkbox>
      </el-checkbox-group>
      <template #footer>
        <el-button @click="columnSettingVisible = false">取消</el-button>
        <el-button type="primary" @click="saveColumnVisibility">确定</el-button>
      </template>
    </el-dialog>

    <!-- CPS 入站 IP 拒绝审计 -->
    <el-dialog v-model="ipDenialsVisible" title="CPS 入站 IP 拒绝记录" width="760px" append-to-body>
      <div class="form-tip" style="margin-bottom: 12px;">{{ selectedAdvertiserName }}：仅展示来源 IP 与拒绝元数据，不保存或展示回调内容。</div>
      <el-table v-loading="ipDenialsLoading" :data="ipDenialsRows" row-key="id" empty-text="暂无拒绝记录">
        <el-table-column prop="created_at" label="时间" min-width="180">
          <template #default="scope">{{ formatDate(scope.row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="source_ip" label="来源 IP" min-width="160" />
        <el-table-column prop="platform" label="上游平台" min-width="130" />
        <el-table-column prop="deny_reason" label="拒绝原因" min-width="180" />
      </el-table>
    </el-dialog>

    <!-- 编辑对话框 -->
    <el-dialog
      v-model="dialogVisible"
      :title="isEdit ? '编辑广告主' : '添加广告主'"
      width="600px"
      :append-to-body="true"
      @close="handleDialogClose"
    >
      <el-form
        ref="formRef"
        :model="formData"
        :rules="formRules"
        label-width="100px"
      >
        <el-form-item label="广告主名称" prop="advertiser_name">
          <el-input v-model="formData.advertiser_name" placeholder="请输入广告主名称" />
        </el-form-item>
        <el-form-item label="邮箱" prop="email">
          <el-input v-model="formData.email" placeholder="请输入邮箱（可选）" />
        </el-form-item>
        <el-form-item label="手机号" prop="mobile">
          <el-input v-model="formData.mobile" placeholder="请输入手机号（可选）" />
        </el-form-item>
        <el-form-item label="广告主参数" prop="advertiser_params">
          <el-input 
            v-model="formData.advertiser_params" 
            type="textarea" 
            :rows="3"
            placeholder="请输入广告主参数（可选）" 
          />
        </el-form-item>
        <el-form-item label="CPS 入站 IP 白名单" prop="cps_inbound_ip_whitelist">
          <el-input
            v-model="formData.cps_inbound_ip_whitelist"
            type="textarea"
            :rows="3"
            maxlength="2048"
            show-word-limit
            placeholder="多个 IP/CIDR 使用英文逗号分隔；例如 203.0.113.10,2001:db8::/32"
          />
          <div class="form-tip">仅限制该上游发送到 CPS 通知入口的来源；支持 IPv4、IPv6 和 CIDR。留空表示拒绝所有 CPS 入站通知。</div>
        </el-form-item>
        <el-form-item label="状态" prop="is_active">
          <el-switch v-model="formData.is_active" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, onBeforeUnmount } from 'vue'
import { useAdvertiserManagementColumnVisibility } from '../../composables/useAdvertiserManagementColumnVisibility'
import { ElMessage, ElMessageBox, ElDialog, ElCheckboxGroup, ElCheckbox } from 'element-plus'
import { Plus, Search, Refresh, Edit, Delete, User, Setting } from '@element-plus/icons-vue'
import { getAdvertisers, createAdvertiser, updateAdvertiser, deleteAdvertiser } from '@/api/advertiser'
import { getCpsAdvertiserInboundIpDenials } from '@/api/cps'
import { logger } from '@/utils/logger'
import { formatDate } from '@/utils/date'

const loading = ref(false)
const submitting = ref(false)
const dialogVisible = ref(false)
const isEdit = ref(false)
const searchKeyword = ref('')
const filterActive = ref(null)
const formRef = ref(null)
const ipDenialsVisible = ref(false)
const ipDenialsLoading = ref(false)
const ipDenialsRows = ref([])
const selectedAdvertiserName = ref('')

const pagination = reactive({
  page: 1,
  pageSize: 20,
  total: 0
})

const tableData = ref([])
let loadRequestId = 0

const {
  columnSettingVisible,
  columnVisibility,
  columnVisibilityArray,
  loadColumnVisibility,
  saveColumnVisibility
} = useAdvertiserManagementColumnVisibility()

const formData = reactive({
  advertiser_name: '',
  email: '',
  mobile: '',
  advertiser_params: '',
  cps_inbound_ip_whitelist: '',
  is_active: true
})

const formRules = {
  advertiser_name: [
    { required: true, message: '请输入广告主名称', trigger: 'blur' }
  ]
}

const openCpsIpDenials = async (row) => {
  selectedAdvertiserName.value = row.advertiser_name || `广告主 #${row.id}`
  ipDenialsVisible.value = true
  ipDenialsLoading.value = true
  try {
    const response = await getCpsAdvertiserInboundIpDenials(row.id, { page: 1, page_size: 100 })
    ipDenialsRows.value = response.data || []
  } catch (error) {
    logger.error('获取 CPS 入站 IP 拒绝记录失败:', error)
    ElMessage.error('获取安全记录失败')
    ipDenialsRows.value = []
  } finally {
    ipDenialsLoading.value = false
  }
}

// 加载数据
const loadData = async () => {
  const requestId = ++loadRequestId
  loading.value = true
  try {
    // 限制 page_size 最大值为 100
    const pageSize = Math.min(pagination.pageSize, 100)
    const params = {
      page: pagination.page,
      page_size: pageSize,
      search: searchKeyword.value || undefined,
      is_active: filterActive.value !== null ? filterActive.value : undefined
    }
    const response = await getAdvertisers(params)
    if (requestId !== loadRequestId) return
    // response已经是标准分页格式，直接使用data和total字段
    tableData.value = response.data || []
    pagination.total = response.total || 0
    // 删除最后一页最后一条后，自动回到仍然存在的最后一页。
    const lastPage = Math.max(1, Math.ceil(pagination.total / pageSize))
    if (pagination.page > lastPage) {
      pagination.page = lastPage
      await loadData()
    }
  } catch (error) {
    if (requestId === loadRequestId) {
      logger.error('获取广告主列表失败:', error)
      ElMessage.error('获取数据失败')
    }
  } finally {
    if (requestId === loadRequestId) loading.value = false
  }
}

// 搜索
const handleSearch = () => {
  pagination.page = 1
  loadData()
}

// 重置
const handleReset = () => {
  searchKeyword.value = ''
  filterActive.value = null
  pagination.page = 1
  loadData()
}

// 添加
const handleAdd = async () => {
  // 先获取最新的CSRF令牌（通过GET请求）
  try {
    await getAdvertisers({ page: 1, page_size: 1 });
  } catch (error) {
    // 即使请求失败，也可能从响应头中获取到CSRF令牌
    console.debug('获取CSRF令牌失败，但可能已从响应头获取:', error);
  }

  isEdit.value = false
  Object.assign(formData, {
    advertiser_name: '',
    email: '',
    mobile: '',
    advertiser_params: '',
    cps_inbound_ip_whitelist: '',
    is_active: true
  })
  dialogVisible.value = true
}

// 编辑
const handleEdit = (row) => {
  isEdit.value = true
  Object.assign(formData, {
    id: row.id,
    advertiser_name: row.advertiser_name,
    email: row.email || '',
    mobile: row.mobile || '',
    advertiser_params: row.advertiser_params || '',
    cps_inbound_ip_whitelist: row.cps_inbound_ip_whitelist || '',
    is_active: row.is_active
  })
  dialogVisible.value = true
}

// 删除
const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定要删除广告主 "${row.advertiser_name}" 吗？`,
      '确认删除',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'warning'
      }
    )
    
    await deleteAdvertiser(row.id)
    // deleteAdvertiser使用returnDataOnly: true，成功时直接返回数据，失败时抛出异常
    ElMessage.success('删除成功')
    loadData()
  } catch (error) {
    if (error !== 'cancel') {
      logger.error('删除广告主失败:', error)
      ElMessage.error('删除失败')
    }
  }
}

// 切换激活状态
const handleToggleActive = async (row) => {
  const originalState = row.is_active
  try {
    await updateAdvertiser(row.id, { is_active: row.is_active })
    loadData()
  } catch (error) {
    // 恢复原状态
    row.is_active = originalState
    
    logger.error('更新广告主激活状态失败:', error)
    
    // 检查是否是401未授权错误（token过期）
    if (error.response && error.response.status === 401) {
      return
    }
    
    // 检查是否是403错误（可能是CSRF token问题）
    if (error.response && error.response.status === 403 && error._handled) {
      return
    }
    
    // 其他错误显示具体错误信息
    const errorMsg = error.response?.data?.detail || error.response?.data?.message || error.message || '更新失败'
    ElMessage.error(errorMsg)
  }
}

// 提交
const handleSubmit = async () => {
  if (!formRef.value) return
  
  await formRef.value.validate(async (valid) => {
    if (!valid) return
    
    submitting.value = true
    try {
      if (isEdit.value) {
        // updateAdvertiser使用returnDataOnly: true，成功时直接返回数据，失败时抛出异常
        await updateAdvertiser(formData.id, formData)
      } else {
        // createAdvertiser使用returnDataOnly: true，成功时直接返回数据，失败时抛出异常
        await createAdvertiser(formData)
      }
      
      // 如果执行到这里，说明操作成功（失败会抛出异常）
      ElMessage.success(isEdit.value ? '更新成功' : '创建成功')
      dialogVisible.value = false
      // 创建成功后重置到第一页并刷新列表
      if (!isEdit.value) {
        pagination.page = 1
      }
      loadData()
    } catch (error) {
      logger.error('提交失败:', error)
      
      // 检查是否是401未授权错误（token过期）
      // 如果是401错误，axios拦截器已经处理了（清除认证信息并跳转到登录页）
      // 这里不需要重复显示错误信息，避免干扰用户体验
      if (error.response && error.response.status === 401) {
        // 401错误已被axios拦截器处理，直接返回，不显示"操作失败"
        return
      }
      
      // 检查是否是403错误（可能是CSRF token问题）
      // 403错误也可能已被axios拦截器处理（自动重试）
      if (error.response && error.response.status === 403) {
        // 如果错误已被处理（标记了_handled），不显示错误信息
        if (error._handled) {
          return
        }
      }
      
      // 其他错误显示具体错误信息
      const errorMsg = error.response?.data?.detail || error.response?.data?.message || error.message || '操作失败'
      ElMessage.error(errorMsg)
    } finally {
      submitting.value = false
    }
  })
}

// 对话框关闭
const handleDialogClose = () => {
  formRef.value?.resetFields()
}

// 分页
const handleSizeChange = (size) => {
  pagination.pageSize = size;
  pagination.page = 1;  // 分页大小变化时重置到第一页
  loadData()
}

const handlePageChange = (page) => {
  pagination.page = page;
  loadData()
}

onMounted(() => {
  loadColumnVisibility()
  loadData()
})

onBeforeUnmount(() => {
  loadRequestId += 1
})
</script>

<style scoped>
.advertiser-management {
  padding: 20px;
}

.page-card {
  min-height: calc(100vh - 100px);
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.header-right {
  display: flex;
  align-items: center;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.header-icon {
  font-size: 20px;
  color: #409eff;
}

.header-title {
  font-size: 18px;
  font-weight: 600;
}

.search-bar {
  display: flex;
  align-items: center;
  margin-bottom: 20px;
  flex-wrap: wrap;
  gap: 10px;
}

/* 确保输入框和下拉框文字不被遮盖 */
.search-bar :deep(.el-input__wrapper) {
  padding-right: 30px; /* 为清除按钮留出空间 */
}

.search-bar :deep(.el-select .el-input__wrapper) {
  padding-right: 30px; /* 为清除按钮和下拉箭头留出空间 */
}

.search-bar :deep(.el-input__inner),
.search-bar :deep(.el-select__input) {
  padding-right: 8px; /* 文字与清除按钮之间的间距 */
  text-overflow: ellipsis;
  overflow: hidden;
  white-space: nowrap;
}

/* 确保清除按钮不遮挡文字 */
.search-bar :deep(.el-input__suffix) {
  right: 8px;
}

.search-bar :deep(.el-select .el-input__suffix) {
  right: 8px;
  display: flex;
  align-items: center;
  gap: 4px;
}

.table-wrapper {
  width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
}

.table-wrapper :deep(.el-table) {
  min-width: 1000px;
}

.form-tip { margin-top: 6px; color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.5; }

.pagination-container {
  margin-top: 20px;
  display: flex;
  justify-content: flex-end;
}

/* 移动端优化 */
@media (max-width: 767px) {
  .advertiser-management {
    padding: 10px;
  }

  .search-bar {
    flex-direction: column;
    align-items: stretch;
  }

  .search-bar > * {
    width: 100% !important;
    margin-left: 0 !important;
  }

  .table-wrapper :deep(.el-table) {
    min-width: 900px;
    font-size: 12px;
  }

  .table-wrapper :deep(.el-table__cell) {
    padding: 8px 4px;
  }
}
</style>

