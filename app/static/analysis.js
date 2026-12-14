'use strict';

const $ = id => document.getElementById(id);
const examples = {
  trend: '2026年8月1日至8月31日，按天统计成交额，分析变化趋势并给出运营建议。',
  cancel: '2026年8月各城市应答后取消率是多少？请分析城市差异并给出改进建议。',
  coupon: '2026年8月至9月各卡券类型的核销人数是多少？请分析核销表现并给出运营建议。',
};
const methodLabels = {
  trend_analysis: '趋势分析', distribution_analysis: '分布分析', anomaly_detection: '异常诊断',
  ranking_analysis: '排名分析', summary_analysis: '汇总分析', empty: '空数据分析',
};
const focusLabels = {
  coupon_performance: '卡券表现', driver_analysis: '司机与运力', order_analysis: '订单与收入',
  key_insight: '关键洞察', general_overview: '综合经营',
};
const typeLabels = {
  data_summary: '数据概览', statistical: '统计发现', llm: '智能洞察', trend: '趋势发现',
  distribution: '分布发现', anomaly: '异常发现',
};
const categoryLabels = {
  data_driven: '数据驱动', coupon: '卡券运营', driver: '司机运营', general: '经营建议', llm: '智能建议',
};
const priorityLabels = {high: '高优先级', medium: '中优先级', low: '低优先级'};
const importanceLabels = {high: '重点洞察', medium: '值得关注', low: '补充发现'};
let currentResult = null;
let busy = false;
let pendingApproval = null;
const approvalReasonLabels = {
  no_limit: '未设置 LIMIT',
  multi_table_join: '多表关联',
};

function hideApproval() {
  $('approval-card').hidden = true;
  pendingApproval = null;
}

function showApproval(data) {
  pendingApproval = {question: data.question, fingerprint: data.fingerprint};
  $('approval-sql').textContent = data.sql || '';
  $('approval-detail').textContent = data.approval_detail || '该查询需要人工确认后才会执行。';
  $('approval-reason').textContent = approvalReasonLabels[data.approval_reason] || data.approval_reason || '需要确认';
  $('approval-card').hidden = false;
  $('stage-badge').textContent = '待确认';
  $('run-note').textContent = 'SQLAgent 已生成查询，确认后才会真正执行并继续分析与报告。';
}

function element(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined && text !== null) item.textContent = String(text);
  return item;
}

function notice(text) {
  $('notice').textContent = text;
  $('notice').hidden = !text;
}

function formatValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'number') return value.toLocaleString('zh-CN', {maximumFractionDigits: 2});
  if (typeof value === 'object') return value.content || JSON.stringify(value);
  return String(value);
}

function setBusy(value) {
  busy = value;
  document.querySelectorAll('button').forEach(button => { button.disabled = value; });
  $('analyze-label').textContent = value ? '正在分析' : '开始分析';
  $('connection-note').textContent = value ? '多 Agent 协作中，请稍候…' : '一次生成完整分析报告';
  $('analysis-form').setAttribute('aria-busy', String(value));
}

function setRunState(running) {
  $('agent-empty').hidden = running;
  $('agent-run').hidden = !running;
  if (!running) return;
  $('stage-badge').textContent = '协作中';
  $('run-note').textContent = '正在执行完整 Agent 链路，结果返回后展示各节点真实耗时。';
  document.querySelectorAll('#agent-steps li').forEach((item, index) => {
    item.className = index === 0 ? 'is-running' : '';
    item.querySelector('.agent-state').textContent = index === 0 ? '执行中' : '等待中';
    item.querySelector('.agent-duration').textContent = '';
  });
}

async function request(question, confirm) {
  const payload = {question};
  if (confirm) payload.confirm = confirm;
  const response = await fetch('/api/query/multi-agent', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  let data;
  try { data = await response.json(); } catch { data = {}; }
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : data.detail && data.detail.message;
    throw new Error(detail || '分析服务暂时不可用，请稍后重试。');
  }
  if (data.stage === 'error' || data.error) throw new Error(data.error || '多 Agent 分析失败。');
  return data;
}

function renderAgentSteps(steps) {
  const byName = new Map((Array.isArray(steps) ? steps : []).map(step => [step.name, step]));
  document.querySelectorAll('#agent-steps li').forEach(item => {
    const step = byName.get(item.dataset.agent) || {};
    const failed = step.status === 'error';
    const done = step.status === 'ok';
    item.className = failed ? 'is-error' : done ? 'is-done' : '';
    item.querySelector('.agent-state').textContent = failed ? '执行失败' : done ? '已完成' : '未执行';
    const duration = Number(step.duration_ms);
    item.querySelector('.agent-duration').textContent = Number.isFinite(duration) && duration > 0
      ? `${duration.toLocaleString('zh-CN', {maximumFractionDigits: 1})} ms`
      : '';
  });
}

function renderInsights(analysis) {
  const host = $('insight-list');
  host.replaceChildren();
  const insights = Array.isArray(analysis.insights) ? analysis.insights : [];
  if (!insights.length) host.append(element('div', 'mini-empty', '本次数据没有生成额外洞察，请查看分析摘要与原始记录。'));
  insights.forEach((insight, index) => {
    const importance = ['high', 'medium', 'low'].includes(insight.importance) ? insight.importance : 'medium';
    const card = element('article', `insight-card importance-${importance}`);
    const head = element('div', 'insight-head');
    head.append(
      element('span', 'insight-number', String(index + 1).padStart(2, '0')),
      element('span', `importance-badge ${importance}`, importanceLabels[importance]),
    );
    card.append(
      head,
      element('p', '', insight.content || '暂无洞察内容'),
      element('span', 'insight-type', typeLabels[insight.type] || String(insight.type || '业务洞察').replaceAll('_', ' ')),
    );
    host.append(card);
  });

  const deep = analysis.details && analysis.details.deep_insights;
  if (!deep || typeof deep !== 'object') return;
  const card = element('article', 'deep-card');
  card.append(element('h3', '', '趋势与关联解读'));
  if (deep.trend) card.append(element('p', '', `趋势：${deep.trend}`));
  if (deep.correlation) card.append(element('p', '', `关联：${deep.correlation}`));
  if (Array.isArray(deep.anomalies) && deep.anomalies.length) {
    const list = element('ul');
    deep.anomalies.forEach(item => list.append(element('li', '', formatValue(item))));
    card.append(list);
  }
  host.append(card);
}

function renderRecommendations(report) {
  const host = $('recommendation-list');
  host.replaceChildren();
  const recommendations = Array.isArray(report.recommendations) ? report.recommendations : [];
  const highCount = recommendations.filter(item => item.priority === 'high').length;
  $('recommendation-count').textContent = `${recommendations.length} 条 · ${highCount} 条高优先级`;
  if (!recommendations.length) host.append(element('div', 'mini-empty', '本次分析暂无行动建议。'));
  recommendations.forEach((recommendation, index) => {
    const priority = ['high', 'medium', 'low'].includes(recommendation.priority) ? recommendation.priority : 'low';
    const card = element('article', 'recommendation-card');
    const head = element('div', 'recommendation-head');
    head.append(
      element('span', 'recommendation-category', `${String(index + 1).padStart(2, '0')} · ${categoryLabels[recommendation.category] || recommendation.category || '运营建议'}`),
      element('span', `priority-badge ${priority}`, priorityLabels[priority]),
    );
    const basis = element('p', 'recommendation-basis');
    basis.append(element('b', '', '建议依据：'), document.createTextNode(formatValue(recommendation.basis || '本次查询与分析结果')));
    card.append(head, element('h3', '', recommendation.action || '暂无建议内容'), basis);
    host.append(card);
  });
}

function numericValue(value) {
  return value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));
}

function renderSnapshot(rows) {
  const host = $('data-bars');
  host.replaceChildren();
  if (!rows.length || !rows[0] || typeof rows[0] !== 'object') {
    $('snapshot-panel').hidden = true;
    return;
  }
  const keys = [...new Set(rows.flatMap(row => Object.keys(row || {})))];
  const valueKey = keys.find(key => rows.some(row => numericValue(row[key])));
  if (!valueKey) {
    $('snapshot-panel').hidden = true;
    return;
  }
  const labelKey = keys.find(key => key !== valueKey && rows.some(row => row[key] !== null && row[key] !== undefined));
  const visibleRows = rows.filter(row => numericValue(row[valueKey])).slice(0, 8);
  const maximum = Math.max(1, ...visibleRows.map(row => Math.abs(Number(row[valueKey]))));
  visibleRows.forEach((row, index) => {
    const value = Number(row[valueKey]);
    const line = element('div', 'bar-row');
    const label = labelKey ? formatValue(row[labelKey]) : `记录 ${index + 1}`;
    const labelNode = element('span', 'bar-label', label);
    labelNode.title = label;
    const track = element('div', 'bar-track');
    const fill = element('div', 'bar-fill');
    fill.style.width = `${Math.max(1, Math.abs(value) / maximum * 100)}%`;
    track.append(fill);
    line.append(labelNode, track, element('span', 'bar-value', formatValue(value)));
    host.append(line);
  });
  $('snapshot-label').textContent = `${valueKey} · 前 ${visibleRows.length} 条`;
  $('snapshot-panel').hidden = visibleRows.length === 0;
}

function renderTable(rows) {
  const host = $('query-data');
  host.replaceChildren();
  $('row-count-label').textContent = `${rows.length} 条记录`;
  if (!rows.length) {
    host.append(element('div', 'mini-empty', '这个时间范围内没有查询记录。'));
    return;
  }
  const keys = [...new Set(rows.flatMap(row => Object.keys(row || {})))];
  const table = element('table');
  const thead = element('thead');
  const headerRow = element('tr');
  keys.forEach(key => {
    const th = element('th', '', key);
    th.scope = 'col';
    headerRow.append(th);
  });
  thead.append(headerRow);
  const tbody = element('tbody');
  rows.forEach(row => {
    const tr = element('tr');
    keys.forEach(key => tr.append(element('td', '', formatValue(row[key]))));
    tbody.append(tr);
  });
  table.append(thead, tbody);
  host.append(table);
}

function render(data) {
  const analysis = data.analysis_result || {};
  const report = data.report_result || {};
  const details = analysis.details || {};
  const quality = analysis.data_quality || {};
  const rows = Array.isArray(data.data) ? data.data : [];
  const insights = Array.isArray(analysis.insights) ? analysis.insights : [];
  const recommendations = Array.isArray(report.recommendations) ? report.recommendations : [];

  $('stage-badge').textContent = '已完成';
  $('run-note').textContent = '三个 Agent 已完成协作，以下为本次执行的真实节点状态。';
  renderAgentSteps(data.steps);
  $('report-question').textContent = data.question || '业务分析报告';
  $('report-summary').textContent = report.summary || data.summary || analysis.analysis || data.insight || '分析已完成。';
  const confidence = Number(report.confidence);
  $('confidence-badge').textContent = Number.isFinite(confidence) ? `报告置信度 ${Math.round(confidence * 100)}%` : '报告已生成';

  $('metric-data').textContent = formatValue(details.data_points ?? rows.length);
  $('metric-insights').textContent = insights.length;
  $('metric-actions').textContent = recommendations.length;
  const latency = Number(data.latency_ms) || 0;
  $('metric-latency').textContent = latency >= 1000 ? `${(latency / 1000).toFixed(1)}s` : `${Math.round(latency)}ms`;

  const method = analysis.method_used || details.method || '';
  $('method-badge').textContent = methodLabels[method] || '业务分析';
  $('evidence-method').textContent = methodLabels[method] || method || '综合分析';
  const rawScore = Number(quality.score);
  const score = Number.isFinite(rawScore) ? Math.min(100, Math.max(0, rawScore)) : 0;
  $('quality-ring').style.setProperty('--score', `${score}%`);
  $('quality-score').textContent = Number.isFinite(rawScore) ? score.toLocaleString('zh-CN', {maximumFractionDigits: 1}) : '—';
  $('quality-label').textContent = ({good: '数据质量良好', fair: '数据质量一般', poor: '数据质量较差', no_data: '暂无数据'})[quality.quality] || '质量未评估';
  $('evidence-fields').textContent = quality.total_fields !== undefined
    ? `${quality.total_fields} / ${quality.null_fields ?? 0}`
    : '—';
  const focusHost = $('focus-list');
  focusHost.replaceChildren();
  const focusAreas = Array.isArray(report.focus_areas) && report.focus_areas.length ? report.focus_areas : ['general_overview'];
  focusAreas.forEach(focus => focusHost.append(element('span', '', focusLabels[focus] || focus)));

  renderInsights(analysis);
  renderRecommendations(report);
  renderSnapshot(rows);
  renderTable(rows);
  $('sql-text').textContent = data.sql || '未返回 SQL';
  $('report').hidden = false;
  $('result-content').hidden = false;
}

function reportMarkdown() {
  if (!currentResult) return '';
  const report = currentResult.report_result || {};
  const analysis = currentResult.analysis_result || {};
  const body = report.formatted_output || [
    '## 分析摘要', report.summary || currentResult.summary || '',
    '## 业务洞察', ...(analysis.insights || []).map(item => `- ${item.content || ''}`),
    '## 运营建议', ...(report.recommendations || []).map((item, index) => `${index + 1}. ${item.action || ''}`),
  ].join('\n\n');
  return `# 网约车分析与报告\n\n**分析问法：** ${currentResult.question || ''}\n\n${body}\n`;
}

$('analysis-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy) return;
  const question = $('analysis-question').value.trim();
  if (!question) {
    notice('请先填写一个明确的业务问题。');
    return;
  }
  setBusy(true);
  setRunState(true);
  notice('');
  $('report').hidden = true;
  $('result-content').hidden = true;
  hideApproval();
  try {
    const data = await request(question);
    if (data.stage === 'needs_approval') {
      currentResult = null;
      showApproval(data);
      renderAgentSteps(data.steps);
      return;
    }
    currentResult = data;
    render(currentResult);
    $('report').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) {
    currentResult = null;
    $('stage-badge').textContent = '生成失败';
    $('run-note').textContent = '本次协作未能完成，请检查问题或后端服务后重试。';
    notice(error.message);
  } finally {
    setBusy(false);
  }
});

$('approval-confirm').addEventListener('click', async () => {
  if (!pendingApproval || busy) return;
  const {question, fingerprint} = pendingApproval;
  setBusy(true);
  setRunState(true);
  notice('');
  hideApproval();
  $('report').hidden = true;
  $('result-content').hidden = true;
  try {
    const data = await request(question, fingerprint);
    if (data.stage === 'needs_approval') {
      showApproval(data);
      return;
    }
    currentResult = data;
    render(currentResult);
    $('report').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) {
    currentResult = null;
    $('stage-badge').textContent = '生成失败';
    $('run-note').textContent = '确认后执行失败，请重试或调整问题。';
    notice(error.message);
  } finally {
    setBusy(false);
  }
});

$('approval-cancel').addEventListener('click', () => {
  hideApproval();
  $('stage-badge').textContent = '已取消';
  $('run-note').textContent = '本次查询已取消，未执行任何 SQL。';
  notice('已取消，未执行查询。');
});

document.querySelectorAll('[data-example]').forEach(button => button.addEventListener('click', () => {
  $('analysis-question').value = examples[button.dataset.example] || '';
  $('analysis-question').focus();
  notice('');
}));

$('copy-report').addEventListener('click', async () => {
  if (!currentResult) return;
  try {
    await navigator.clipboard.writeText(reportMarkdown());
    $('copy-report').textContent = '已复制';
    setTimeout(() => { $('copy-report').textContent = '复制报告'; }, 1600);
  } catch {
    notice('浏览器未允许复制，请使用“下载 Markdown”。');
  }
});

$('download-report').addEventListener('click', () => {
  if (!currentResult) return;
  const blob = new Blob([reportMarkdown()], {type: 'text/markdown;charset=utf-8'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `网约车分析报告-${new Date().toISOString().slice(0, 10)}.md`;
  link.click();
  URL.revokeObjectURL(url);
});

document.querySelectorAll('nav a[href^="#"]').forEach(link => link.addEventListener('click', event => {
  const target = document.querySelector(link.getAttribute('href'));
  if (!target) return;
  event.preventDefault();
  target.scrollIntoView({behavior: 'smooth', block: 'start'});
  document.querySelectorAll('nav a').forEach(item => item.classList.toggle('active', item === link));
}));

const preset = new URLSearchParams(location.search).get('q');
if (preset && preset.trim()) $('analysis-question').value = preset.trim();
