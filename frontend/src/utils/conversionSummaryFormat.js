/**
 * 工具模块 - 转化总览字段格式化
 * @file utils/conversionSummaryFormat.js
 */
import { ElMessage } from 'element-plus';
import { getDefaultMonthDateRange } from './dateRangeFormat';

export { getDefaultMonthDateRange };

/** 客户侧转化数展示（受 Cap 限制） */
export function getDisplayConversion(conversions, cap, isAdmin) {
  if (!isAdmin && cap > 0) {
    return Math.min(conversions, cap);
  }
  return conversions;
}

/** Element Plus 表格汇总行 */
export function buildConversionTableSummaries(param, summaryData, isAdmin) {
  const { columns, data } = param;
  const sums = [];
  const totalClicks = data.reduce((sum, item) => sum + (Number(item.click_count) || 0), 0);
  const totalConversions = summaryData.total_conversions || 0;
  const totalCr = totalClicks > 0 ? ((totalConversions / totalClicks) * 100).toFixed(2) : '0.00';
  const totalPo = summaryData.total_po || 0;
  const totalPoAfterDiscount = summaryData.total_po_after_discount || 0;
  const totalProfit = summaryData.total_profit || 0;

  columns.forEach((column, index) => {
    const prop = column.property;
    if (!prop) {
      sums[index] = index === 0 ? '汇总' : '';
      return;
    }
    if (prop === 'click_count') sums[index] = totalClicks;
    else if (prop === 'conversion_count') sums[index] = totalConversions;
    else if (prop === 'cr') sums[index] = `${totalCr}%`;
    else if (prop === 'po' && isAdmin) sums[index] = totalPo.toFixed(2);
    else if (prop === 'po_after_discount') sums[index] = totalPoAfterDiscount.toFixed(2);
    else if (prop === 'profit' && isAdmin) sums[index] = totalProfit.toFixed(2);
    else sums[index] = '';
  });
  return sums;
}

/**
 * 将字段安全编码为 CSV 单元格，并防止非可信文本被电子表格解释为公式。
 * CSV 双引号转义与公式注入防护是两件事，必须同时处理。
 */
function toSafeCsvCell(value, protectFormula = false) {
  let text = value === null || value === undefined ? '' : String(value);
  // 只对非可信文本字段防公式注入，不能把负数金额等合法数值变成文本。
  // 检查前导空白/控制字符后是否为电子表格公式前缀。
  let firstNonControlIndex = 0;
  while (
    firstNonControlIndex < text.length
    && text.charCodeAt(firstNonControlIndex) <= 0x20
  ) {
    firstNonControlIndex += 1;
  }
  const startsWithFormulaPrefix = ['=', '+', '-', '@'].includes(
    text[firstNonControlIndex],
  );
  if (protectFormula && startsWithFormulaPrefix) {
    text = `'${text}`;
  }
  // CSV 标准要求字段内双引号写成两个双引号；统一引用所有字段以处理逗号/换行。
  return `"${text.replace(/"/g, '""')}"`;
}

/** 导出当前表格为 CSV（Excel 可打开） */
export function exportConversionStatsCsv(statsList, isAdmin) {
  if (!statsList?.length) {
    ElMessage.warning('没有数据可导出');
    return;
  }
  const headers = [
    'Offer ID',
    'Offer Name',
    'Advertiser',
    'Publisher',
    'Click',
    'Conversion',
    'CR',
    'Revenue',
    'Pub Revenue',
    'Profit',
    '上游单价',
    '下游单价',
    'GEO',
    'Currency',
    'Currency Source',
    'Currency Breakdown',
  ];
  const csvData = [headers.map(toSafeCsvCell).join(',')];
  statsList.forEach((row) => {
    csvData.push(
      [
        row.offer_id ?? '',
        row.offer_name ?? '',
        row.advertiser_name ?? '',
        row.publisher_name ?? '',
        row.click_count ?? 0,
        row.conversion_count ?? 0,
        `${row.cr ?? 0}%`,
        // 后端 Decimal 金额以字符串传输；不能直接调用字符串的 toFixed()。
        isAdmin ? (row.po ?? '') : '',
        row.po_after_discount ?? '',
        isAdmin && row.po != null && row.po_after_discount != null
          ? (Number(row.po) - Number(row.po_after_discount)).toFixed(2)
          : '',
        isAdmin ? (row.adv_po ?? '') : '',
        row.pub_po ?? '',
        row.geo ?? '',
        row.currency ?? '',
        row.currency_source ?? '',
        (row.currency_groups || []).length > 1
          ? row.currency_groups.map((group) => {
            const details = [
              `${group.currency || 'LEGACY_UNKNOWN'}/${group.currency_source || 'legacy_unknown'}`,
              `count=${group.conversion_count ?? 0}`,
            ];
            if (isAdmin && group.po != null) details.push(`PO=${group.po}`);
            if (group.po_after_discount != null) details.push(`Pub=${group.po_after_discount}`);
            return details.join(' ');
          }).join('; ')
          : '',
      ].map((value, index) => toSafeCsvCell(value, [1, 2, 3, 12].includes(index))).join(','),
    );
  });
  const bom = '\ufeff';
  const blob = new Blob([bom + csvData.join('\n')], { type: 'text/csv;charset=utf-8;' });
  const link = document.createElement('a');
  const url = URL.createObjectURL(blob);
  link.setAttribute('href', url);
  link.setAttribute('download', `转化总览_${new Date().toISOString().slice(0, 10)}.csv`);
  link.style.visibility = 'hidden';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
  ElMessage.success('导出成功');
}
