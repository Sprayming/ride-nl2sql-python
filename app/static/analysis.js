'use strict';

const $ = id => document.getElementById(id);
const examples = {
  trend: '2026年8月1日至8月31日，按天统计成交额，分析变化趋势并给出运营建议。',
  refund: '2026年8月各城市退款率是多少？请分析城市差异并给出改进建议。',
  after_sale: '2026年8月至9月各售后原因的售后单量是多少？请分析退款结构并给出运营建议。',
};
const methodLabels = {
  trend_analysis: '趋势分析', distribution_analysis: '分布分析', anomaly_detection: '异常诊断',
  ranking_analysis: '排名分析', summary_analysis: '汇总分析', empty: '空数据分析',
};
const focusLabels = {
  after_sale_performance: '售后与退款', buyer_analysis: '买家与分层', order_analysis: '订单与成交',
  key_insight: '关键洞察', general_overview: '综合经营',
};
const typeLabels = {
  data_summary: '数据概览', statistical: '统计发现', llm: '智能洞察', trend: '趋势发现',
  distribution: '分布发现', anomaly: '异常发现',
};
const categoryLabels = {
  data_driven: '数据驱动', after_sale: '售后运营', buyer: '买家运营', general: '经营建议', llm: '智能建议',
};
const priorityLabels = {high: '高优先级', medium: '中优先级', low: '低优先级'};
const importanceLabels = {high: '重点洞察', medium: '值得关注', low: '补充发现'};
let currentResult = null;
let busy = false;
let pendingApproval = null;
let pendingPlan = null;
let clarifyContext = null;
let lastRows = [];
const approvalReasonLabels = {
  no_limit: '未设置 LIMIT',
  multi_table_join: '多表关联',
};
const dimensionLabels = {
  none: '合计', day: '按天', month: '按月', city: '按城市',
  after_sale_reason: '按售后原因', buyer_level: '按买家分层',
};
const sourceLabels = {fast: '语义模型直出', semantic: '受控计划', llm: '模型生成 SQL'};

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

function hideClarify() {
  $('clarify-card').hidden = true;
  clarifyContext = null;
}

function hideConfirm() {
  $('confirm-card').hidden = true;
  pendingPlan = null;
}

function planField(key, value) {
  const row = document.createElement('div');
  row.append(element('dt', '', key), element('dd', '', value || '—'));
  return row;
}

function cnDate(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
  return match ? `${Number(match[1])}年${Number(match[2])}月${Number(match[3])}日` : '';
}

// 澄清卡：口径不明确时由用户点选指标、维度、时间，再拼成一句话重新规划
function showClarify(data, mode) {
  clarifyContext = {
    question: data.question,
    mode,
    options: Array.isArray(data.options) ? data.options : [],
    metric: (data.plan && data.plan.metric) || '',
    dimension: (data.plan && (data.plan.dimensions || [])[0]) || 'none',
  };
  const missing = data.missing_fields || [];
  $('clarify-reason').textContent = missing.length ? `缺少 ${missing.join(' / ')}` : '待补充';
  $('clarify-detail').textContent = data.reason || '这个问题的口径还不够明确，补充指标或时间后才会生成 SQL。';
  $('clarify-text').value = '';
  const range = data.suggested || data.data_range || {};
  $('clarify-start').value = (data.plan && data.plan.start) || range.start || '';
  $('clarify-end').value = (data.plan && data.plan.end) || range.end || '';
  if (!clarifyContext.metric && clarifyContext.options.length) {
    clarifyContext.metric = clarifyContext.options[0].key;
  }
  renderMetricChips();
  renderDimensionChips();
  $('clarify-card').hidden = false;
  $('stage-badge').textContent = '待补充';
  $('clarify-card').scrollIntoView({behavior: 'smooth', block: 'start'});
}

function renderMetricChips() {
  const host = $('clarify-metrics');
  host.replaceChildren();
  clarifyContext.options.forEach(option => {
    const chip = element('button', 'chip', option.name);
    chip.type = 'button';
    if (option.key === clarifyContext.metric) chip.classList.add('is-active');
    chip.addEventListener('click', () => {
      clarifyContext.metric = option.key;
      clarifyContext.dimension = 'none';
      renderMetricChips();
      renderDimensionChips();
    });
    host.append(chip);
  });
  if (!clarifyContext.options.length) host.append(element('span', 'evidence-caption', '暂无可选口径'));
}

function renderDimensionChips() {
  const host = $('clarify-dimensions');
  host.replaceChildren();
  const option = clarifyContext.options.find(item => item.key === clarifyContext.metric);
  const allowed = (option && option.dimensions && option.dimensions.length) ? option.dimensions : ['none'];
  if (!allowed.includes(clarifyContext.dimension)) clarifyContext.dimension = allowed[0];
  allowed.forEach(key => {
    const chip = element('button', 'chip', dimensionLabels[key] || key);
    chip.type = 'button';
    if (key === clarifyContext.dimension) chip.classList.add('is-active');
    chip.addEventListener('click', () => {
      clarifyContext.dimension = key;
      renderDimensionChips();
    });
    host.append(chip);
  });
}

// 把点选结果拼成一句标准问法；填了自由描述就以描述为准
function clarifyQuestion() {
  const text = $('clarify-text').value.trim();
  if (text) return text;
  const option = clarifyContext.options.find(item => item.key === clarifyContext.metric) || {};
  const start = $('clarify-start').value;
  const end = $('clarify-end').value;
  const dimension = clarifyContext.dimension === 'none'
    ? ''
    : (dimensionLabels[clarifyContext.dimension] || '');
  const parts = [];
  if (start && end) {
    if (start > end) throw new Error('结束日期不能早于开始日期。');
    parts.push(`${cnDate(start)}至${cnDate(end)}`);
  }
  parts.push(`${dimension}统计${option.name || ''}`);
  const question = `${parts.join('，')}。`;
  if (!option.name) throw new Error('请先选择一个指标口径。');
  return question;
}

function showConfirm(data) {
  pendingPlan = {planId: data.plan_id, question: data.question};
  $('confirm-source').textContent = sourceLabels[data.sql_source] || '待执行计划';
  const host = $('confirm-plan');
  host.replaceChildren();
  const plan = data.plan;
  if (plan) {
    host.append(
      planField('指标口径', plan.metric_label),
      planField('时间范围', plan.start && plan.end ? `${plan.start} 至 ${plan.end}` : '未限定'),
      planField('分组', (plan.dimension_labels || []).join('、') || '合计（不分组）'),
    );
    if (plan.city) host.append(planField('城市', plan.city));
  } else {
    host.append(planField('口径', '由模型直接生成 SQL，未走语义模型'));
  }
  $('confirm-sql').textContent = data.sql || '未返回 SQL';
  $('confirm-card').hidden = false;
  $('stage-badge').textContent = '待确认';
  $('confirm-card').scrollIntoView({behavior: 'smooth', block: 'start'});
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

function clearRunError() {
  $('run-error').hidden = true;
  $('run-error-text').textContent = '';
  $('run-error-login').hidden = true;
}

function showRunError(message, needLogin) {
  $('run-error-text').textContent = message;
  $('run-error-login').hidden = !needLogin;
  $('run-error').hidden = false;
}

// 失败时把原因写在失败位置：区分权限、登录和普通服务错误，并清掉误导性的“执行中”。
function handleRunFailure(error, fallbackNote) {
  const status = error && error.status;
  const role = (window.Rbac && window.Rbac.role && window.Rbac.role()) || '';
  const message = (error && error.message) || '分析服务暂时不可用，请稍后重试。';
  if (status === 403) {
    $('stage-badge').textContent = '权限不足';
    $('run-note').textContent = '请求在权限校验阶段被拒绝，三个 Agent 均未执行，也没有查询数据库。';
    showRunError(`当前账号角色${role ? `：${role}` : ''}。${message}`, true);
  } else if (status === 401) {
    $('stage-badge').textContent = '登录已过期';
    $('run-note').textContent = '登录状态已失效，本次请求未执行。';
    showRunError(message, true);
  } else {
    $('stage-badge').textContent = '生成失败';
    $('run-note').textContent = fallbackNote;
    showRunError(message, false);
  }
  renderAgentSteps([], '未执行');
  notice(message);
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
    const detail = typeof data.detail === 'string'
      ? data.detail
      : data.detail && (data.detail.message || data.detail.reason);
    const fallback = response.status === 401 ? '登录已过期，请重新登录。'
      : response.status === 403 ? '当前账号没有分析权限。'
      : '分析服务暂时不可用，请稍后重试。';
    const error = new Error(detail || fallback);
    error.status = response.status;
    throw error;
  }
  if (data.stage === 'error' || data.error) throw new Error(data.error || '多 Agent 分析失败。');
  return data;
}

function renderAgentSteps(steps, blockedLabel = '待确认') {
  const byName = new Map((Array.isArray(steps) ? steps : []).map(step => [step.name, step]));
  document.querySelectorAll('#agent-steps li').forEach(item => {
    const step = byName.get(item.dataset.agent) || {};
    const failed = step.status === 'error';
    const done = step.status === 'ok';
    const blocked = step.status === 'blocked';
    item.className = failed ? 'is-error' : done ? 'is-done' : blocked ? 'is-blocked' : '';
    item.querySelector('.agent-state').textContent = failed ? '执行失败'
      : done ? '已完成'
      : blocked ? blockedLabel : '未执行';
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
  lastRows = rows || [];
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
  $('source-panel').hidden = false;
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
  return `# 电商售后分析与报告\n\n**分析问法：** ${currentResult.question || ''}\n\n${body}\n`;
}

async function runAnalysis(question) {
  setBusy(true);
  setRunState(true);
  notice('');
  $('report').hidden = true;
  $('result-content').hidden = true;
  $('source-panel').hidden = true;
  hideApproval();
  hideClarify();
  hideConfirm();
  clearRunError();
  try {
    const data = await request(question);
    if (data.stage === 'needs_approval') {
      currentResult = null;
      showApproval(data);
      renderAgentSteps(data.steps);
      return;
    }
    if (data.stage === 'clarify') {
      // 多 Agent 链路同样先澄清口径，补充后再跑完整链路
      currentResult = null;
      renderAgentSteps(data.steps);
      showClarify(data, 'analysis');
      return;
    }
    if (data.stage === 'rejected') {
      // 口径不在支持范围：明确告知，不显示成「已完成」或「生成失败」
      currentResult = null;
      renderAgentSteps(data.steps, '已拒绝');
      $('stage-badge').textContent = '口径不支持';
      $('run-note').textContent = data.reason || '这个问题不在当前支持范围内。';
      notice(data.reason || '这个问题不在当前支持范围内。');
      return;
    }
    currentResult = data;
    render(currentResult);
    $('report').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) {
    currentResult = null;
    handleRunFailure(error, '本次协作未能完成，具体原因见上方提示。');
  } finally {
    setBusy(false);
  }
}

$('analysis-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy) return;
  const question = $('analysis-question').value.trim();
  if (!question) {
    notice('请先填写一个明确的业务问题。');
    return;
  }
  await runAnalysis(question);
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
  $('source-panel').hidden = true;
  clearRunError();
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
    handleRunFailure(error, '确认后执行失败，具体原因见上方提示。');
  } finally {
    setBusy(false);
  }
});

$('run-error-login').addEventListener('click', () => {
  try {
    localStorage.removeItem('ride_token');
    localStorage.removeItem('ride_role');
  } catch (e) { /* ignore */ }
  location.href = '/login';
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

function csvCell(value) {
  const text = value === null || value === undefined ? '' : String(value);
  return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function downloadCsv(rows) {
  if (!rows || !rows.length) {
    notice('暂无可导出的数据，请先取数。');
    return;
  }
  const columns = [...new Set(rows.flatMap(row => Object.keys(row || {})))];
  const lines = [columns.map(csvCell).join(',')]
    .concat(rows.map(row => columns.map(key => csvCell(row[key])).join(',')));
  // 加 BOM，Excel 打开中文表头不乱码
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], {type: 'text/csv;charset=utf-8'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `取数结果-${new Date().toISOString().slice(0, 10)}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

async function planData(question) {
  const response = await fetch('/api/query/data', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({question, mode: 'plan'}),
  });
  let data = {};
  try { data = await response.json(); } catch { data = {}; }
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : '取数失败';
    throw new Error(detail);
  }
  return data;
}

async function executeConfirmedPlan() {
  if (!pendingPlan) return;
  const {planId, question} = pendingPlan;
  hideConfirm();
  currentResult = null;
  setBusy(true);
  notice('');
  try {
    const response = await fetch('/api/query/data', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({question, mode: 'execute', plan_id: planId}),
    });
    let data = {};
    try { data = await response.json(); } catch { data = {}; }
    if (!response.ok) {
      const detail = typeof data.detail === 'string' ? data.detail : '取数失败';
      throw new Error(detail);
    }
    const rows = data.data || [];
    renderTable(rows);
    $('sql-text').textContent = data.sql || '未返回 SQL';
    $('source-panel').hidden = false;
    $('stage-badge').textContent = '取数完成';
    downloadCsv(rows);
    notice(`已取数 ${data.row_count ?? rows.length} 条（${data.execution_mode === 'fast' ? '语义模型直出' : '模型生成 SQL'}），CSV 已开始下载。`);
    $('source-panel').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) {
    notice(error.message || '取数失败');
  } finally {
    setBusy(false);
  }
}

// 单 Agent 取数：先出计划（澄清卡 / 确认卡），确认后才查库并导出 CSV
async function startDataFetch(question) {
  setBusy(true);
  notice('');
  hideClarify();
  hideConfirm();
  try {
    const data = await planData(question);
    if (data.stage === 'clarify') {
      showClarify(data, 'data');
      notice('口径还不明确：选好指标与时间后才会生成 SQL，确认前不查库。');
      return;
    }
    if (data.stage !== 'confirm') {
      notice(data.message || '未能生成取数计划');
      return;
    }
    showConfirm(data);
  } catch (error) {
    notice(error.message || '取数失败');
  } finally {
    setBusy(false);
  }
}

$('export-csv').addEventListener('click', async () => {
  const question = $('analysis-question').value.trim();
  if (!question) {
    notice('请先填写业务问题。');
    return;
  }
  if (busy) return;
  await startDataFetch(question);
});

$('confirm-run').addEventListener('click', async () => {
  if (busy || !pendingPlan) return;
  await executeConfirmedPlan();
});

$('confirm-cancel').addEventListener('click', () => {
  hideConfirm();
  $('stage-badge').textContent = '已取消';
  notice('已取消，未执行任何 SQL。');
});

$('clarify-apply').addEventListener('click', async () => {
  if (busy || !clarifyContext) return;
  let question;
  try {
    question = clarifyQuestion();
  } catch (error) {
    notice(error.message);
    return;
  }
  const mode = clarifyContext.mode;
  hideClarify();
  if (mode === 'analysis') {
    $('analysis-question').value = question;
    await runAnalysis(question);
    return;
  }
  await startDataFetch(question);
});

$('clarify-cancel').addEventListener('click', () => {
  hideClarify();
  $('stage-badge').textContent = '已取消';
  notice('已取消，未生成任何查询。');
});

$('download-csv').addEventListener('click', () => {
  const rows = (currentResult && currentResult.data) || lastRows;
  downloadCsv(rows);
});

// 仪表盘「智能查询」带 ?q= 跳转过来时，把问题预填进输入框
(() => {
  const incoming = new URLSearchParams(location.search).get('q');
  if (!incoming) return;
  $('analysis-question').value = incoming;
  $('analysis-question').focus();
})();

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
  link.download = `电商售后分析报告-${new Date().toISOString().slice(0, 10)}.md`;
  link.click();
  URL.revokeObjectURL(url);
});

document.querySelectorAll('.sidebar nav a[data-view]').forEach(link => link.addEventListener('click', event => {
  event.preventDefault();
  switchView(link.dataset.view);
}));

const preset = new URLSearchParams(location.search).get('q');
if (preset && preset.trim()) $('analysis-question').value = preset.trim();

// ==== 查询历史 ====
let historyItems = [];
let activeHistoryId = null;

function switchView(view) {
  const isHistory = view === 'history';
  $('view-workspace').hidden = isHistory;
  $('view-history').hidden = !isHistory;
  document.querySelectorAll('.sidebar nav a[data-view]').forEach(link => {
    link.classList.toggle('active', link.dataset.view === view);
  });
  if (isHistory) loadHistory();
}

const historyStatusMeta = {
  success: {label: '成功', cls: 'is-success'},
  rejected: {label: '不支持', cls: 'is-rejected'},
  error: {label: '失败', cls: 'is-error'},
};

function historyStatusOf(status) {
  return historyStatusMeta[status] || historyStatusMeta.success;
}

function historyDate(value) {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function renderHistoryList() {
  const host = $('history-list');
  host.replaceChildren();
  historyItems.forEach(item => {
    const card = element('article', 'history-item');
    if (item.id === activeHistoryId) card.classList.add('is-open');
    const left = element('div');
    left.append(element('p', 'history-q', item.question || '（无问题）'));
    const meta = element('div', 'history-meta');
    const rows = Array.isArray(item.data) ? item.data.length : 0;
    meta.append(
      element('span', '', `#${item.id}`),
      element('span', '', historyDate(item.created_at)),
      element('span', '', rows ? `${rows} 条数据` : '未落数据'),
      element('span', '', item.latency_ms ? `${Math.round(item.latency_ms)} ms` : '—'),
    );
    const statusMeta = historyStatusOf(item.status);
    const status = element('span', `history-status ${statusMeta.cls}`, statusMeta.label);
    meta.append(status);
    left.append(meta);
    card.append(left);

    const actions = element('div', 'history-actions');
    const star = element('button', `history-star${item.is_favorite ? ' is-on' : ''}`, item.is_favorite ? '★' : '☆');
    star.type = 'button';
    star.title = item.is_favorite ? '取消收藏' : '收藏';
    star.addEventListener('click', async event => {
      event.stopPropagation();
      await toggleHistoryFavorite(item);
    });
    const del = element('button', 'history-del', '删除');
    del.type = 'button';
    del.addEventListener('click', async event => {
      event.stopPropagation();
      await deleteHistoryItem(item);
    });
    actions.append(star, del);
    card.append(actions);

    card.addEventListener('click', () => openHistoryDetail(item.id));
    host.append(card);
  });
}

async function loadHistory() {
  $('history-total').textContent = '加载中';
  try {
    const resp = await fetch('/api/history/?page=1&page_size=50');
    if (!resp.ok) throw new Error('加载失败');
    const data = await resp.json();
    historyItems = Array.isArray(data.items) ? data.items : [];
    $('history-total').textContent = `${Number(data.total || 0)} 条`;
    $('history-empty').hidden = historyItems.length > 0;
    renderHistoryList();
  } catch (error) {
    historyItems = [];
    $('history-total').textContent = '加载失败';
    $('history-empty').hidden = false;
    $('history-list').replaceChildren();
    notice(`查询历史加载失败：${error.message}`);
  }
}

async function openHistoryDetail(id) {
  activeHistoryId = id;
  renderHistoryList();
  const card = $('history-detail');
  card.hidden = false;
  $('history-detail-question').textContent = '加载中…';
  $('history-detail-meta').textContent = '';
  $('history-detail-sql').textContent = '';
  $('history-detail-data').replaceChildren();
  try {
    const resp = await fetch(`/api/history/${id}`);
    if (!resp.ok) throw new Error('记录不存在或已过期');
    const item = await resp.json();
    $('history-detail-question').textContent = item.question || '历史详情';
    $('history-detail-meta').textContent = historyDate(item.created_at);
    $('history-detail-sql').textContent = item.sql || '（本次未记录 SQL）';

    const facts = $('history-detail-facts');
    facts.replaceChildren();
    const rows = Array.isArray(item.data) ? item.data.length : 0;
    const pairs = [
      ['状态', historyStatusOf(item.status).label],
      ['数据量', rows ? `${rows} 条` : '—'],
      ['耗时', item.latency_ms ? `${Math.round(item.latency_ms)} ms` : '—'],
      ['Token', item.tokens_used || '—'],
    ];
    pairs.forEach(([k, v]) => {
      const wrap = element('div');
      wrap.append(element('dt', '', k), element('dd', '', String(v)));
      facts.append(wrap);
    });

    const errorBlock = $('history-detail-error-block');
    errorBlock.hidden = !item.error_message;
    $('history-detail-error').textContent = item.error_message || '';

    const summaryBlock = $('history-detail-summary-block');
    summaryBlock.hidden = !item.summary;
    $('history-detail-summary').textContent = item.summary || '';
    const recoBlock = $('history-detail-reco-block');
    recoBlock.hidden = !item.recommendation;
    $('history-detail-reco').textContent = item.recommendation || '';

    $('history-detail-rows').textContent = rows ? `${rows} 条` : '';
    renderHistoryTable(Array.isArray(item.data) ? item.data : []);
    card.scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) {
    $('history-detail-question').textContent = '加载失败';
    $('history-detail-sql').textContent = error.message;
  }
}

function renderHistoryTable(rows) {
  const host = $('history-detail-data');
  host.replaceChildren();
  if (!rows.length) {
    host.append(element('div', 'mini-empty', '这条历史没有保存数据快照。'));
    return;
  }
  const columns = Object.keys(rows[0] || {});
  const table = document.createElement('table');
  const thead = document.createElement('thead');
  const headRow = document.createElement('tr');
  columns.forEach(c => {
    const th = document.createElement('th');
    th.textContent = c;
    headRow.append(th);
  });
  thead.append(headRow);
  const tbody = document.createElement('tbody');
  rows.slice(0, 50).forEach(row => {
    const tr = document.createElement('tr');
    columns.forEach(c => {
      const td = document.createElement('td');
      const v = row[c];
      td.textContent = v === null || v === undefined ? '—' : String(v);
      tr.append(td);
    });
    tbody.append(tr);
  });
  table.append(thead, tbody);
  host.append(table);
}

async function toggleHistoryFavorite(item) {
  try {
    const resp = await fetch(`/api/history/${item.id}/favorite`, {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({is_favorite: !item.is_favorite}),
    });
    if (!resp.ok) throw new Error('需要 operator 及以上权限，或记录已失效');
    await loadHistory();
  } catch (error) {
    notice(`收藏失败：${error.message}`);
  }
}

async function deleteHistoryItem(item) {
  if (!confirm(`确定删除这条历史记录吗？\n\n${item.question || ''}`)) return;
  try {
    const resp = await fetch(`/api/history/${item.id}`, {method: 'DELETE'});
    if (!resp.ok) throw new Error('需要 operator 及以上权限，或记录已失效');
    if (activeHistoryId === item.id) {
      activeHistoryId = null;
      $('history-detail').hidden = true;
    }
    await loadHistory();
  } catch (error) {
    notice(`删除失败：${error.message}`);
  }
}

$('history-refresh').addEventListener('click', () => loadHistory());
$('history-export').addEventListener('click', () => {
  window.location.href = '/api/history/export/csv';
});
$('history-detail-close').addEventListener('click', () => {
  activeHistoryId = null;
  $('history-detail').hidden = true;
  renderHistoryList();
});
