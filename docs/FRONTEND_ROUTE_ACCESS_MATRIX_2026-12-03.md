# 前端路由与角色验收矩阵（2026-12-03）

> 来源：`frontend/src/router/index.js` 当前 main 路由定义。前端路由权限仅用于导航体验；所有 API 必须继续由后端独立授权。本表是页面验收追踪清单，不代表未标记页面已经通过人工验收。

## 顶层路由

| 路径 | 行为 | 认证 | 当前 E2E |
|---|---|---|---|
| `/` | 重定向到 `/login` | 公开入口 | 已做浏览器冒烟 |
| `/login` | 登录页 | 无需认证 | 已做浏览器冒烟 |
| `/app` | 主布局，默认重定向 Dashboard | 需要认证 | 已做浏览器冒烟 |
| `/:pathMatch(.*)*` | 404 | 公开错误页 | 已做浏览器冒烟 |

## /app 子路由

| 路径 | 路由名称 | 额外权限 meta | 类型 | 当前 E2E |
|---|---|---|---|---|
| `/app` | （匿名/重定向） | 继承 /app requiresAuth；无额外角色限制 | 重定向 | 已做浏览器冒烟 |
| `/app/dashboard` | Dashboard | requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/ad-data` | （匿名/重定向） | 继承 /app requiresAuth；无额外角色限制 | 重定向 | 已做浏览器冒烟 |
| `/app/ad-data/daily-report` | DailyReportSummary | requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/ad-data/daily-report/country` | DailyReportCountry | requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/ad-data/daily-report/ad-unit` | DailyReportAdUnit | requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/ad-data/daily-report/ad-unit-country` | （匿名/重定向） | 继承 /app requiresAuth；无额外角色限制 | 重定向 | 已做浏览器冒烟 |
| `/app/ad-data/detail-report` | DailyReportDetail | requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/ad-data/tb-search-data` | TBSearchData | requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/admin/ad-data-rows` | AdminAdDataRows | requiresAdmin, requiresAdDataAccess | 页面 | 已做浏览器冒烟 |
| `/app/admin/ad-data-health` | AdDataHealth | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/users` | UserManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/products` | ProductManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/import-training` | ImportTraining | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/scheduled-tasks` | ScheduledTaskManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/gam-scheduler` | GamSchedulerConfig | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/audit-logs` | AuditLogManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/third-party-reports` | ThirdPartyReportManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/postback` | PostbackManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/postback-ip-whitelist` | PostbackIpWhitelist | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/short-links` | ShortLinkManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/advertisers` | AdvertiserManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/publishers` | PublisherManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/offers` | OfferManagement | requiresPublisher | 页面 | 已做浏览器冒烟 |
| `/app/admin/caps` | CapManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/discounts` | DiscountManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/cps-monitoring` | CPSMonitoring | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/cps-bindings` | CPSBindingManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/conversion-deductions` | ConversionDeductionManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/deduction-stats` | DeductionStats | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/deduction-logs` | DeductionLogs | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/affiliate-test` | AffiliateTest | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/conversion-summary` | ConversionSummary | requiresPublisher | 页面 | 已做浏览器冒烟 |
| `/app/admin/conversion-log` | （匿名/重定向） | requiresAdmin | 重定向 | 已做浏览器冒烟 |
| `/app/admin/click-log` | ClickLog | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/sessions` | SessionManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/telegram-notification-config` | TelegramNotificationConfig | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/cache` | CacheManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/cloak-management` | CloakManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/sensitive-path-probes` | SensitivePathProbeManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/countries` | CountryManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/monitoring` | MonitoringDashboard | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/monitoring/alerts` | AlertManagement | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/monitoring/trends` | TrendAnalysis | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/admin/optimization` | PerformanceOptimization | requiresAdmin | 页面 | 已做浏览器冒烟 |
| `/app/client/user-management` | ClientUserManagement | requiresAuth, requiresClientAccess | 页面 | 已做浏览器冒烟 |
| `/app/api-documentation` | ApiDocumentation | requiresApiEnabled | 页面 | 已做浏览器冒烟 |

## 当前自动化覆盖

- 登录/认证：表单校验、错误密码、成功登录、退出登录。
- 管理端核心页面深链接：用户、产品、广告主、渠道、Offer、Cap、扣量。
- 系统管理页深链接：任务调度、GAM Scheduler、审计日志、Telegram 通知配置、国家、监控、告警、趋势、性能优化。
- 关键业务流：Postback、第三方上报 Outbox、CPS 绑定/监控/未知投递审批、扣量统计/日志导出。
- 角色边界：客户不能访问管理员 Postback/会话管理；客户可访问子用户管理；API 未启用客户不能访问 API 文档，API 已启用客户可以访问。
- 移动端：导航抽屉打开、菜单跳转和自动关闭。
- 顶层 404：未知路径展示 404 页面，返回链接指向 `/app/dashboard`，点击后成功进入 Dashboard。

## 尚未完成的页面验收

标记为“待覆盖”的路由仍需按业务风险逐批补齐：API 请求契约、loading/error/empty、筛选/分页/导出、重复提交、破坏性操作确认、桌面/移动端布局与真实角色边界。冒烟测试只证明页面能够挂载和路由权限基础行为，不等同于完整业务验收。

## 2026-12-03 路由冒烟覆盖更新

PR #352 已验证根路径登录重定向、登录后访问 /app 的默认 Dashboard 重定向，以及 3 个兼容/旧路径重定向。当前 47 个 /app 子路由均已纳入 Playwright 冒烟（页面挂载或预期重定向）。PR #362 已补齐顶层未知路径 404 冒烟：验证 404 标题、返回 Dashboard 链接及点击后的真实路由跳转。该状态不代表每个页面的完整交互、真实 API 数据或生产角色验收已经完成。

## 完成规则

1. 新增或修改路由时同步更新本矩阵和自动化测试。
2. 每个路由至少覆盖管理员/适用客户角色、直接 URL、浏览器刷新和返回导航。
3. 页面 API 的 401/403、5xx、空数据、分页边界必须分别验证。
4. 生产端角色权限以服务端鉴权为准，不能仅凭前端守卫判断安全。
5. 未真实验证的页面明确保持“待覆盖”，不得将全站审计描述为已完成。
