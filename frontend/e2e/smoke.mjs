import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseURL = process.env.E2E_BASE_URL || 'http://127.0.0.1:4173';
const browser = await chromium.launch({ headless: true });
const failures = [];

const mockApi = async (page) => {
  let currentUser = null;
  let retryAttemptCreated = false;
  let retryAttemptStatus = 'awaiting_approval';

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request();
    const pathname = new URL(request.url()).pathname;
    const headers = {
      'content-type': 'application/json; charset=utf-8',
      'x-csrf-token': 'isolated-e2e-csrf-token'
    };

    if (pathname === '/api/v1/auth/login' && request.method() === 'POST') {
      const form = new URLSearchParams(request.postData() || '');
      const username = form.get('username') || '';
      const password = form.get('password') || '';

      if (password === 'wrong-password') {
        await route.fulfill({
          status: 401,
          headers,
          body: JSON.stringify({ detail: '用户名或密码不正确' })
        });
        return;
      }

      const isClient = username === 'e2e_client' || username === 'e2e_api_client';
      const isApiClient = username === 'e2e_api_client';
      currentUser = isClient
        ? {
            id: isApiClient ? 203 : 202,
            username,
            full_name: isApiClient ? 'E2E API 客户' : 'E2E 客户',
            role: 'client',
            has_publisher: !isApiClient,
            api_enabled: isApiClient,
            client: { has_publisher: !isApiClient }
          }
        : {
            id: 101,
            username,
            full_name: 'E2E 管理员',
            role: 'admin',
            has_publisher: false
          };

      await route.fulfill({
        status: 200,
        headers: {
          ...headers,
          'set-cookie': 'access_token=e2e-isolated-session; HttpOnly; Path=/; SameSite=Lax'
        },
        body: JSON.stringify({ token_type: 'bearer', user: currentUser })
      });
      return;
    }

    const normalizedPath = pathname.replace(/\/+$/, '');
    if (pathname === '/api/v1/conversion-deductions/stats' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: {
            original_volume: 10, deducted_volume: 1, final_volume: 9,
            volume_deduction_ratio: 0.1, original_amount: 100,
            deducted_amount: 10, final_amount: 90, amount_deduction_ratio: 0.1,
            currency_summaries: [{
              currency: 'USD', currency_source: 'advertiser',
              original_amount: 100, deducted_amount: 10, final_amount: 90,
              amount_deduction_ratio: 0.1
            }],
            items: []
          }
        })
      });
      return;
    }

    if (pathname === '/api/v1/conversion-deductions/stats/export' && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        headers: {
          'content-type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          'content-disposition': "attachment; filename*=UTF-8''%E6%89%A3%E9%87%8F%E7%BB%9F%E8%AE%A1.xlsx"
        },
        body: 'isolated-e2e-xlsx'
      });
      return;
    }

    if (pathname === '/api/v1/conversion-deductions/logs/export' && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        headers: {
          'content-type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          'content-disposition': "attachment; filename*=UTF-8''%E6%89%A3%E9%87%8F%E6%97%A5%E5%BF%97.xlsx"
        },
        body: 'isolated-e2e-logs-xlsx'
      });
      return;
    }

    if (pathname === '/api/v1/cps/options' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: {
            advertisers: [{ id: 11, name: 'E2E 上游广告主' }],
            publishers: [{ id: 22, name: 'E2E 下游渠道' }]
          }
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/bindings' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: [{
            id: 1, advertiser_id: 11, advertiser_name: 'E2E 上游广告主',
            publisher_id: 22, publisher_name: 'E2E 下游渠道',
            is_active: true, enable_volume_deduction: true, volume_deduction_ratio: '0.100000',
            enable_amount_deduction: false, amount_deduction_ratio: '0.000000'
          }],
          total: 1, page: 1, page_size: 20, total_pages: 1
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/stats' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: [{
            advertiser_id: 11, publisher_id: 22, currency: 'USD',
            currency_source: 'advertiser', decision: 'forward',
            forward_status: 'sent', event_count: 1,
            original_amount: '10.00', deducted_amount: '0.00', final_amount: '10.00'
          }]
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/decisions' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: [{
            id: 1, created_at: '2026-12-02T09:00:00', conversion_id: 'e2e-cps-conversion',
            advertiser_name: 'E2E 上游广告主', publisher_name: 'E2E 下游渠道',
            decision: 'forward', forward_status: 'sent', original_amount: '10.00',
            deducted_amount: '0.00', final_amount: '10.00', currency: 'USD',
            currency_source: 'advertiser'
          }, {
            id: 9, created_at: '2026-12-02T09:01:00', conversion_id: 'e2e-cps-unknown',
            advertiser_name: 'E2E 上游广告主', publisher_name: 'E2E 下游渠道',
            decision: 'forward', forward_status: 'unknown', original_amount: '10.00',
            deducted_amount: '0.00', final_amount: '10.00', currency: 'USD',
            currency_source: 'advertiser'
          }],
          total: 2, page: 1, page_size: 20, total_pages: 1
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/forward-logs' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: [{
            created_at: '2026-12-02T09:00:00', conversion_id: 'e2e-cps-conversion',
            advertiser_name: 'E2E 上游广告主', publisher_name: 'E2E 下游渠道',
            success: true, response_status: 200, cps_decision: 'forward',
            cps_final_amount: '10.00', currency: 'USD', currency_source: 'advertiser'
          }],
          total: 1, page: 1, page_size: 20, total_pages: 1
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/unknown-decisions' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: [{
            id: 9, created_at: '2026-12-02T09:00:00', conversion_id: 'e2e-cps-unknown',
            platform: 'e2e', event_name: 'Purchase', advertiser_id: 11, publisher_id: 22,
            final_amount: '10.00', currency: 'USD',
            latest_review_outcome: 'confirmed_not_delivered',
            has_active_retry_attempt: false, can_request_retry: true
          }],
          total: 1, page: 1, page_size: 20, total_pages: 1
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/decisions/9/retry-attempts' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({
          success: true,
          data: retryAttemptCreated ? [{
            id: 100, attempt_number: 1, status: retryAttemptStatus,
            requested_by_user_id: 202, approved_by_user_id: retryAttemptStatus === 'approved' ? 101 : null,
            reason: 'E2E 已确认下游未收到该转化', evidence_reference: 'e2e-ticket-100',
            approval_reason: retryAttemptStatus === 'approved' ? 'E2E 独立管理员审批' : null,
            final_amount: '10.00', currency: 'USD', created_at: '2026-12-02T09:00:00', approved_at: null
          }] : []
        })
      });
      return;
    }

    if (pathname === '/api/v1/cps/decisions/9/retry-attempts' && request.method() === 'POST') {
      retryAttemptCreated = true;
      retryAttemptStatus = 'awaiting_approval';
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({ success: true, idempotent_replay: false, data: { attempt_id: 100, attempt_number: 1, status: retryAttemptStatus } })
      });
      return;
    }

    if (pathname === '/api/v1/cps/retry-attempts/100/approve' && request.method() === 'POST') {
      retryAttemptStatus = 'approved';
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({ success: true, data: { attempt_id: 100, status: 'approved', outbox_status: 'pending', dispatch_started: false } })
      });
      return;
    }

    if (pathname === '/api/v1/cps/retry-attempts/100/audits' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({ success: true, data: [
          { id: 1, actor_type: 'user', actor_user_id: 202, action: 'requested', reason: 'E2E 已确认下游未收到该转化', created_at: '2026-12-02T09:00:00' },
          { id: 2, actor_type: 'user', actor_user_id: 101, action: 'approved', reason: 'E2E 独立管理员审批', created_at: '2026-12-02T09:01:00' }
        ] })
      });
      return;
    }

    if (pathname === '/api/v1/cps/decisions/9/reviews' && request.method() === 'GET') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({ code: 200, message: 'success', data: [] })
      });
      return;
    }

    if (normalizedPath === '/api/v1/third-party-reports' && request.method() === 'GET') {
      const reportUrl = new URL(request.url());
      const adsidFilter = reportUrl.searchParams.get('adsid');
      if (adsidFilter === 'slow-e2e' || adsidFilter === 'fast-e2e') {
        if (adsidFilter === 'slow-e2e') {
          await new Promise(resolve => setTimeout(resolve, 500));
        }
        await route.fulfill({
          status: 200, headers,
          body: JSON.stringify({
            code: 200, message: 'success',
            data: [{
              id: adsidFilter === 'slow-e2e' ? 91 : 92,
              source: 'postback', adsid: adsidFilter,
              event: 'Purchase',
              conversion_id: adsidFilter === 'slow-e2e' ? 'slow-result' : 'fast-result',
              currency: 'USD', amount: '1.00', status: 'failed',
              attempt_count: 1, max_attempts: 12,
              outbox_enqueued: true, outbox_processing: false,
              can_requeue: false, use_hash: true
            }],
            total: 1, page: 1, page_size: 10, total_pages: 1
          })
        });
        return;
      }
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({
          code: 200,
          message: 'success',
          data: [
            {
              id: 1, source: 'postback', adsid: 'e2e-ad-retry', event: 'Purchase',
              conversion_id: 'e2e-conversion-retry', currency: 'USD', amount: '9.50',
              status: 'failed', attempt_count: 2, max_attempts: 12,
              response_status: 503, log_id: null, created_at: '2026-11-11T10:00:00',
              report_start_time: '2026-11-11T09:00:00',
              next_retry_time: new Date(Date.now() + 300000).toISOString(),
              outbox_enqueued: true, outbox_error_category: '第三方请求超时',
              can_requeue: true, outbox_payload_editable: false, outbox_processing: false, use_hash: true
            },
            {
              id: 2, source: 'postback', adsid: 'e2e-ad-config-missing', event: 'Purchase',
              conversion_id: 'e2e-conversion-config-missing', currency: 'USD', amount: '1.00',
              status: 'failed', attempt_count: 12, max_attempts: 12,
              response_status: null, log_id: null, created_at: '2026-11-11T10:01:00',
              report_start_time: null, next_retry_time: null,
              outbox_enqueued: true,
              outbox_error_category: '像素配置缺失或不可用；检查配置后可重新排队',
              can_requeue: false, outbox_payload_editable: false, outbox_processing: false, use_hash: true
            }
          ],
          total: 2,
          page: 1,
          page_size: 10,
          total_pages: 1
        })
      });
      return;
    }

    if (normalizedPath === '/api/v1/third-party-reports/stats/summary' && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: { total: 2, success: 0, failed: 2, pending: 0, source_stats: { postback: 2 }, event_stats: { Purchase: 2 } }
        })
      });
      return;
    }

    if (normalizedPath === '/api/v1/third-party-reports/2' && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({
          code: 200, message: 'success',
          data: {
            id: 2, source: 'postback', adsid: 'e2e-ad-config-missing', event: 'Purchase',
            conversion_id: 'e2e-conversion-config-missing', currency: 'USD', amount: '1.00',
            status: 'failed', attempt_count: 12, max_attempts: 12,
            response_status: null, log_id: null, created_at: '2026-11-11T10:01:00',
            report_start_time: null, report_success_time: null, completed_at: null,
            outbox_enqueued: true, next_retry_time: null,
            error_message: '像素配置缺失或不可用；检查配置后可重新排队',
            email: 'a***@example.invalid', ip: '203.0.*.*',
            phone: '415****0123', ua: '[已隐藏]', use_hash: true,
            report_params: '{"data":[{"user_data":{"client_ip_address":"203.0.*.*","client_user_agent":"[已隐藏]"}}]}'
          }
        })
      });
      return;
    }

    if (normalizedPath.startsWith('/api/v1/third-party-reports/') && normalizedPath.endsWith('/retry') && request.method() === 'POST') {
      await route.fulfill({
        status: 200, headers,
        body: JSON.stringify({ code: 200, message: '已重新排队，后台 worker 将处理；请稍后刷新查看结果', data: { success: true } })
      });
      return;
    }

    if (normalizedPath === '/api/v1/monitoring/metrics' && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({
          code: 200,
          message: 'success',
          data: {
            api: {
              qps: 0,
              average_duration: 0,
              error_rate: 0,
              request_count: 0,
              percentiles: { p50: 0, p90: 0, p95: 0, p99: 0 }
            },
            resources: {
              cpu: { current: 0, min: 0, max: 0 },
              memory: { current: 0, min: 0, max: 0 },
              disk: { current: 0, min: 0, max: 0 },
              logs: {
                usage_mb: 0,
                soft_limit_mb: 2048,
                hard_limit_mb: 4096,
                usage_percent_soft: 0,
                soft_limit_hit: false,
                hard_limit_hit: false,
                queue_dropped_delta: 0,
                queue_usage_ratio: 0
              }
            },
            slow_requests: [],
            alerts: [],
            paths: []
          }
        })
      });
      return;
    }

    if (pathname.endsWith('/dashboard/stats')) {
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({ code: 200, message: 'success', data: { stats: [] } })
      });
      return;
    }

    if (pathname.endsWith('/dashboard/trends')) {
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({ code: 200, message: 'success', data: { dates: [], series: [] } })
      });
      return;
    }

    if (pathname.endsWith('/users/me')) {
      await route.fulfill({
        status: 200,
        headers,
        body: JSON.stringify({ code: 200, message: 'success', data: currentUser || {} })
      });
      return;
    }

    await route.fulfill({
      status: 200,
      headers,
      body: JSON.stringify({
        code: 200,
        message: 'success',
        data: [],
        total: 0,
        page: 1,
        page_size: 20,
        total_pages: 0
      })
    });
  });
};

const newPage = async (viewport) => {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on('pageerror', (error) => failures.push(error.message));
  await mockApi(page);
  return { context, page };
};

const loginAs = async (page, username, password = 'correct-password') => {
  await page.goto(baseURL + '/login');
  await page.locator('#username').fill(username);
  await page.locator('#password').fill(password);
  await page.getByRole('button', { name: '登录' }).click();
};

try {
  // 桌面端：表单校验、错误密码、成功登录、管理员菜单导航、退出登录。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await page.goto(baseURL + '/login');
    await page.getByRole('button', { name: '登录' }).click();
    await page.locator('.el-form-item__error').first().waitFor({ timeout: 5000 });

    await page.locator('#username').fill('e2e_admin');
    await page.locator('#password').fill('wrong-password');
    await page.getByRole('button', { name: '登录' }).click();
    await page.getByText('用户名或密码不正确', { exact: false }).first().waitFor({ timeout: 5000 });
    assert.match(new URL(page.url()).pathname, /\/login$/);

    await page.locator('#password').fill('correct-password');
    await page.getByRole('button', { name: '登录' }).click();
    await page.waitForURL('**/app/dashboard', { timeout: 15000 });
    await page.getByText('广告数据平台', { exact: true }).waitFor({ timeout: 10000 });

    await page.locator('.desktop-sidebar .el-menu-item').filter({ hasText: 'Postback管理' }).click();
    await page.waitForURL('**/app/admin/postback', { timeout: 10000 });
    await page.getByRole('heading', { name: 'Postback 转化管理' }).waitFor({ timeout: 10000 });

    // 第三方 Outbox：只有后端判定可重新排队的失败事件显示操作按钮。
    await page.goto(baseURL + '/app/admin/third-party-reports');
    await page.getByRole('heading', { name: '第三方上报日志' }).waitFor({ timeout: 10000 });
    const reportRows = page.locator('.el-table__body-wrapper tbody tr');
    await reportRows.nth(1).waitFor({ timeout: 10000 });
    assert.equal(await reportRows.nth(0).getByRole('button', { name: '重新排队' }).count(), 1);
    assert.equal(await reportRows.nth(1).getByRole('button', { name: '重新排队' }).count(), 0);
    // 已经尝试发送的 Outbox 载荷不可编辑，也不可切换哈希方式。
    assert.equal(await reportRows.nth(0).getByRole('button', { name: '编辑' }).count(), 0);
    assert.equal(await reportRows.nth(0).getByRole('button', { name: '启用' }).count(), 0);

    await reportRows.nth(1).getByRole('button', { name: '详情' }).click();
    await page.getByRole('dialog', { name: '上报日志详情' })
      .getByText('像素配置缺失或不可用；检查配置后可重新排队', { exact: false })
      .waitFor({ timeout: 5000 });
    assert.equal(await page.getByText('203.0.113.77', { exact: false }).count(), 0);
    await page.locator('.report-detail-dialog .el-dialog__headerbtn').click();

    await reportRows.nth(0).getByRole('button', { name: '重新排队' }).click();
    await page.getByText('确定将这条失败的 Outbox 事件重新排队吗？', { exact: false }).waitFor({ timeout: 5000 });
    await page.locator('.el-message-box').getByRole('button', { name: '确定' }).click();
    await page.getByText('已重新排队，后台 worker 将处理', { exact: false }).waitFor({ timeout: 5000 });

    // 快速连续筛选：慢响应先发、快响应后发，最终只能保留最新筛选结果。
    const adsidSearch = page.locator('input[name="adsid"]');
    await adsidSearch.fill('slow-e2e');
    await page.getByRole('button', { name: '查询' }).click();
    await adsidSearch.fill('fast-e2e');
    await page.getByRole('button', { name: '查询' }).click();
    await page.getByText('fast-result', { exact: true }).waitFor({ timeout: 5000 });
    await page.waitForTimeout(650);
    assert.equal(await page.getByText('fast-result', { exact: true }).count(), 1);
    assert.equal(await page.getByText('slow-result', { exact: true }).count(), 0);

    // CPS 上下游 M:N 配置与统计页面：覆盖 API 响应包装、表格加载和 Tab 切换。
    await page.locator('.desktop-sidebar .el-sub-menu').filter({ hasText: 'CPS中转管理' }).click();
    await page.locator('.desktop-sidebar .el-menu-item')
      .filter({ hasText: '上下游绑定与扣量配置' }).click();
    await page.waitForURL('**/app/admin/cps-bindings', { timeout: 10000 });
    await page.getByText('CPS 上下游绑定与扣量配置', { exact: true }).waitFor({ timeout: 10000 });
    await page.getByText('E2E 上游广告主', { exact: true }).first().waitFor({ timeout: 10000 });
    await page.locator('.desktop-sidebar .el-menu-item')
      .filter({ hasText: '扣量统计与转发明细' }).click();
    await page.waitForURL('**/app/admin/cps-monitoring', { timeout: 10000 });
    await page.getByText('CPS 扣量统计与转发明细', { exact: true }).waitFor({ timeout: 10000 });
    await page.getByRole('tab', { name: '扣量决策明细' }).click();
    await page.locator('.el-tabs__content .el-tab-pane:visible')
      .getByText('e2e-cps-conversion', { exact: true }).waitFor({ timeout: 10000 });
    await page.getByRole('tab', { name: '下游转发记录' }).click();
    await page.locator('.el-tabs__content .el-tab-pane:visible')
      .getByText('e2e-cps-conversion', { exact: true }).waitFor({ timeout: 10000 });
    await page.getByRole('tab', { name: '未知投递核对' }).click();
    const unknownPane = page.locator('.el-tabs__content .el-tab-pane:visible');
    await unknownPane.getByText('e2e-cps-unknown', { exact: true }).waitFor({ timeout: 10000 });
    await unknownPane.getByRole('button', { name: '申请受控补发' }).click();
    await page.locator('.el-dialog:visible').getByRole('textbox').last()
      .fill('E2E 已核对下游日志，确认未收到该转化');
    await page.locator('.el-dialog:visible').getByRole('button', { name: '提交申请' }).click();
    await page.locator('.el-dialog:visible').getByText('awaiting_approval', { exact: true }).waitFor({ timeout: 10000 });
    await page.locator('.el-dialog:visible').getByRole('button', { name: '审批' }).click();
    await page.locator('.el-message-box:visible').locator('textarea').fill('E2E 独立管理员复核证据并批准');
    await page.locator('.el-message-box:visible').getByRole('button', { name: '确认审批' }).click();
    await page.locator('.el-dialog:visible').getByText('approved', { exact: true }).waitFor({ timeout: 10000 });
    await page.locator('.el-dialog:visible').getByRole('button', { name: '审计' }).click();
    await page.locator('.el-dialog:visible').last().getByText('requested', { exact: true }).waitFor({ timeout: 10000 });
    await page.locator('.el-dialog:visible').last().locator('.el-dialog__headerbtn').click();
    await page.locator('.el-dialog:visible').first().locator('.el-dialog__headerbtn').click();
    await page.getByRole('tab', { name: '扣量决策明细' }).click();
    const resolvedDecisionRow = page.locator('.el-tabs__content .el-tab-pane:visible .el-table__row')
      .filter({ hasText: 'e2e-cps-unknown' });
    await resolvedDecisionRow.getByRole('button', { name: '补发记录' }).click();
    await page.locator('.el-dialog:visible').getByText('approved', { exact: true }).waitFor({ timeout: 10000 });
    await page.locator('.el-dialog:visible').last().locator('.el-dialog__headerbtn').click();

    await page.getByRole('button', { name: /退出登录/ }).click();
    await page.getByText('确定要退出登录吗？', { exact: false }).waitFor({ timeout: 5000 });
    await page.locator('.el-message-box').getByRole('button', { name: '确定' }).click();
    await page.waitForURL('**/login', { timeout: 10000 });
    await context.close();
  }

  // 未登录访问站点根路径应进入登录页。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await page.goto(baseURL + '/');
    await page.waitForURL('**/login', { timeout: 10000 });
    assert.equal(new URL(page.url()).pathname, '/login');
    await context.close();
  }

  // 管理端页面矩阵：验证多个独立管理页的深链接、角色守卫和首屏组件可挂载。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await loginAs(page, 'e2e_admin');
    await page.waitForURL('**/app/dashboard', { timeout: 15000 });

    const adminRoutes = [
      { path: '/app/admin/users', selector: '.user-management-container' },
      { path: '/app/admin/products', selector: '.header-title', title: '产品管理' },
      { path: '/app/admin/advertisers', selector: '.header-title', title: '广告主管理' },
      { path: '/app/admin/publishers', selector: '.header-title', title: '渠道管理' },
      { path: '/app/admin/offers', selector: '.header-title', title: 'Offer管理' },
      { path: '/app/admin/caps', selector: '.header-title', title: 'Cap管理' },
      { path: '/app/admin/discounts', selector: '.header-title', title: '扣量管理' },
      { path: '/app/admin/scheduled-tasks', selector: '.scheduled-task-management-container' },
      { path: '/app/admin/gam-scheduler', selector: '.gam-scheduler-page' },
      { path: '/app/admin/audit-logs', selector: '.audit-log-management-container' },
      { path: '/app/admin/telegram-notification-config', selector: '.telegram-notification-config' },
      { path: '/app/admin/countries', selector: '.country-management' },
      { path: '/app/admin/monitoring', selector: '.monitoring-dashboard' },
      { path: '/app/admin/monitoring/alerts', selector: '.alert-management' },
      { path: '/app/admin/monitoring/trends', selector: '.trend-analysis' },
      { path: '/app/admin/optimization', selector: '.performance-optimization' },
      { path: '/app/admin/postback-ip-whitelist', selector: '.ip-whitelist-container' },
      { path: '/app/admin/short-links', selector: '.short-link-management' },
      { path: '/app/admin/conversion-deductions', selector: '.conversion-deduction-management' },
      { path: '/app/admin/affiliate-test', selector: '.affiliate-test' },
      { path: '/app/admin/click-log', selector: '.click-log' },
      { path: '/app/admin/sessions', selector: '.session-management-container' },
      { path: '/app/admin/cache', selector: '.cache-management' },
      { path: '/app/admin/cloak-management', selector: '.cloak-management' },
      { path: '/app/admin/sensitive-path-probes', selector: '.page' },
    ];

    for (const route of adminRoutes) {
      await page.goto(baseURL + route.path);
      await page.waitForURL(`**${route.path}`, { timeout: 10000 });
      const pageRoot = page.locator(route.selector);
      if (route.title) {
        await pageRoot.filter({ hasText: route.title }).first().waitFor({ timeout: 10000 });
      } else {
        await pageRoot.waitFor({ timeout: 10000 });
      }
      assert.equal(new URL(page.url()).pathname, route.path, `管理页面深链接错误：${route.path}`);
    }

    // 404 页面返回链接必须指向真实 Dashboard 路由。
    await page.goto(baseURL + '/__e2e_not_found__');
    await page.locator('.not-found-container h1').filter({ hasText: '404 - 页面未找到' }).waitFor({ timeout: 10000 });
    assert.equal(await page.locator('.back-link').getAttribute('href'), '/app/dashboard');
    await page.locator('.back-link').click();
    await page.waitForURL('**/app/dashboard', { timeout: 10000 });

    const redirectRoutes = [
      { path: '/app', expected: '/app/dashboard' },
      { path: '/app/admin/conversion-log', expected: '/app/admin/postback' },
      { path: '/app/ad-data', expected: '/app/ad-data/detail-report' },
      { path: '/app/ad-data/daily-report/ad-unit-country', expected: '/app/ad-data/detail-report' },
    ];
    for (const route of redirectRoutes) {
      await page.goto(baseURL + route.path);
      await page.waitForURL(`**${route.expected}`, { timeout: 10000 });
      assert.equal(new URL(page.url()).pathname, route.expected, `路由重定向错误：${route.path}`);
    }

    const adDataRoutes = [
      { path: '/app/ad-data/daily-report', selector: '.daily-report-container' },
      { path: '/app/ad-data/daily-report/country', selector: '.daily-report-container' },
      { path: '/app/ad-data/daily-report/ad-unit', selector: '.daily-report-container' },
      { path: '/app/ad-data/detail-report', selector: '.daily-report-container' },
      { path: '/app/ad-data/tb-search-data', selector: '.ad-data-container' },
      { path: '/app/admin/ad-data-rows', selector: '.ad-data-container' },
      { path: '/app/admin/ad-data-health', selector: '.ad-data-health-page' },
      { path: '/app/admin/import-training', selector: '.ml-model-management' },
    ];

    for (const route of adDataRoutes) {
      await page.goto(baseURL + route.path);
      await page.waitForURL(`**${route.path}`, { timeout: 10000 });
      await page.locator(route.selector).waitFor({ timeout: 10000 });
      assert.equal(new URL(page.url()).pathname, route.path, `广告数据页面深链接错误：${route.path}`);
    }

    await context.close();
  }

  // 财务统计导出：必须通过带认证的 Axios Blob 下载器，不能依赖 window.open 丢失登录态。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await loginAs(page, 'e2e_admin');
    await page.waitForURL('**/app/dashboard', { timeout: 15000 });
    await page.goto(baseURL + '/app/admin/deduction-stats');
    await page.locator('.deduction-stats .header-title').waitFor({ timeout: 15000 });
    await page.waitForFunction(() => {
      const button = [...document.querySelectorAll('button')].find((item) => item.innerText.includes('导出统计'));
      return button && !button.disabled;
    }, undefined, { timeout: 10000 });
    const downloadPromise = page.waitForEvent('download', { timeout: 10000 });
    await page.getByRole('button', { name: '导出统计' }).click();
    const download = await downloadPromise;
    assert.equal(download.suggestedFilename(), '扣量统计.xlsx');
    await context.close();
  }

  // 扣量日志导出同样必须走统一认证的 Blob 下载器。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await loginAs(page, 'e2e_admin');
    await page.waitForURL('**/app/dashboard', { timeout: 15000 });
    await page.goto(baseURL + '/app/admin/deduction-logs');
    await page.locator('.deduction-logs .header-title').waitFor({ timeout: 15000 });
    await page.waitForFunction(() => {
      const button = [...document.querySelectorAll('button')].find((item) => item.innerText.includes('导出日志'));
      return button && !button.disabled;
    }, undefined, { timeout: 10000 });
    const downloadPromise = page.waitForEvent('download', { timeout: 10000 });
    await page.getByRole('button', { name: '导出日志' }).click();
    const download = await downloadPromise;
    assert.equal(download.suggestedFilename(), '扣量日志.xlsx');
    await context.close();
  }

  // 移动端：真实抽屉菜单交互、点击导航后自动关闭并进入目标页面。
  {
    const { context, page } = await newPage({ width: 390, height: 844 });
    await loginAs(page, 'e2e_admin');
    await page.waitForURL('**/app/dashboard', { timeout: 15000 });
    await page.getByRole('button', { name: '打开导航菜单' }).click();
    await page.locator('.el-drawer').waitFor({ state: 'visible', timeout: 5000 });
    await page.locator('.drawer-menu-scroll .el-menu-item')
      .filter({ hasText: 'Postback管理' })
      .click();
    await page.waitForURL('**/app/admin/postback', { timeout: 10000 });
    await page.getByRole('heading', { name: 'Postback 转化管理' }).waitFor({ timeout: 10000 });
    await page.locator('.el-drawer').waitFor({ state: 'hidden', timeout: 5000 });
    await context.close();
  }

  // 客户角色：不显示管理员菜单，手动访问管理员路由也必须被路由守卫拦截。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await loginAs(page, 'e2e_client');
    await page.waitForURL('**/app/admin/conversion-summary', { timeout: 15000 });
    assert.equal(
      await page.locator('.desktop-sidebar .el-menu-item').filter({ hasText: 'Postback管理' }).count(),
      0
    );

    await page.goto(baseURL + '/app/admin/postback');
    await page.waitForURL('**/app/admin/conversion-summary', { timeout: 10000 });
    assert.equal(
      await page.locator('.desktop-sidebar .el-menu-item').filter({ hasText: 'Postback管理' }).count(),
      0
    );

    // 会话管理是管理员系统功能：客户即使直接输入 URL 也必须被守卫拦截。
    await page.goto(baseURL + '/app/admin/sessions');
    await page.waitForURL('**/app/admin/conversion-summary', { timeout: 10000 });
    assert.equal(new URL(page.url()).pathname, '/app/admin/conversion-summary');

    // 客户专属子用户管理页应允许客户角色访问。
    await page.goto(baseURL + '/app/client/user-management');
    await page.waitForURL('**/app/client/user-management', { timeout: 10000 });
    await page.locator('.client-user-management-container').waitFor({ timeout: 10000 });

    // 未开启 API 的客户不能访问 API 文档。
    await page.goto(baseURL + '/app/api-documentation');
    await page.waitForURL('**/app/admin/conversion-summary', { timeout: 10000 });
    await context.close();
  }

  // 已开启 API 的客户可以直接访问 API 对接文档。
  {
    const { context, page } = await newPage({ width: 1365, height: 900 });
    await loginAs(page, 'e2e_api_client');
    await page.waitForURL('**/app/dashboard', { timeout: 15000 });
    await page.goto(baseURL + '/app/api-documentation');
    await page.waitForURL('**/app/api-documentation', { timeout: 10000 });
    await page.locator('.api-documentation-container').waitFor({ timeout: 10000 });
    await context.close();
  }

  assert.deepEqual(failures, [], '浏览器页面发生未捕获异常');
  process.stdout.write('Browser E2E passed: login validation, core/system/admin-operations/ad-data route and redirect matrices, auth failure/success, admin navigation, Outbox retry eligibility/details, logout, mobile drawer, client RBAC.\n');
} finally {
  await browser.close();
}
