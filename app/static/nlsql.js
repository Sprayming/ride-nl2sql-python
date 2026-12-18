'use strict';
const $ = id => document.getElementById(id);
const labels = {gmv:'成交额',order_count:'订单量',avg_order_amount:'客单价',refund_rate:'退款率',refund_orders:'退款单量',after_sale_orders:'售后单量',refund_amount:'退款金额',refund_completion_rate:'退款完成率',active_buyers:'下单买家数',category_gmv:'品类GMV',category_gmv_share:'品类GMV占比',physical_order_count:'实物订单量',freight_income:'运费收入',avg_freight_per_order:'单均运费',physical_refund_rate:'实物退款率',card_refund_apply_cnt:'权益卡退款申请量',card_refund_approved_cnt:'权益卡退款通过量',card_refund_amount:'权益卡退款金额',card_refund_approve_rate:'权益卡退款通过率',card_redeemed_reject_cnt:'权益卡核销后拒退量'};
const dimensions = {none:'合计（不分组）',day:'按天',month:'按月',city:'按城市',after_sale_reason:'按售后原因',buyer_level:'按买家分层',category:'按品类',freight_zone:'按运费区'};
const categories = {virtual:'权益卡',physical:'实物'};
const freightZones = {free:'江浙沪包邮',normal:'其余地区',remote:'偏远地区'};
const allowed = {gmv:['none','day','month','city'],order_count:['none','day','month','city'],avg_order_amount:['none','day','month','city'],refund_rate:['none','day','month','city'],refund_orders:['none','day','month','city'],after_sale_orders:['none','day','month','city','after_sale_reason'],refund_amount:['none','day','month','city','after_sale_reason'],refund_completion_rate:['none','day','month','city','after_sale_reason'],active_buyers:['none','day','month','city','buyer_level']};
let session = null, busy = false;

function dayOffset(value, days) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) throw new Error('请选择完整日期。');
  const date = new Date(value + 'T00:00:00Z');
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0,10) !== value) throw new Error('日期无效。');
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0,10);
}
function cnDate(value) { const [y,m,d] = value.split('-').map(Number); return `${y}年${m}月${d}日`; }
function notice(text) { $('notice').textContent = text; $('notice').hidden = !text; }
function setBusy(value) {
  busy = value;
  document.querySelectorAll('button').forEach(button => { button.disabled = value; });
  $('connection-note').textContent = value ? '正在处理，请稍候…' : '确认前不会执行 SQL';
}

async function request(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data;
  try { data = await response.json(); } catch { data = {}; }
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : '';
    const fallback = response.status === 404
      ? '会话不存在或已过期，请重新提问。'
      : response.status === 409
        ? '这张确认卡已失效，已刷新最新状态。'
        : response.status === 400
          ? '当前操作不适用，请核对输入和会话状态。'
          : '服务暂时不可用，请检查后端日志后重试。';
    const error = new Error(detail || fallback);
    error.status = response.status;
    throw error;
  }
  return data;
}

async function perform(action) {
  if (busy) return;
  setBusy(true);
  notice('');
  try { await action(); }
  catch (error) {
    if (error.status === 409 && session) {
      try { session = await request('/api/nlsql/session/' + encodeURIComponent(session.id)); render(); } catch { /* 保留原错误 */ }
    }
    notice(error.message);
  } finally { setBusy(false); }
}

async function sendAction(action, payload = {}) {
  const id = encodeURIComponent(session.id);
  const revision = session.revision;
  if (action === 'confirm') return request(`/api/nlsql/session/${id}/confirm`, {revision});
  if (action === 'cancel') return request(`/api/nlsql/session/${id}/cancel`, {revision});
  if (action === 'message') return request(`/api/nlsql/session/${id}/message`, {revision, text: payload.text});
  if (action === 'choice') return request(`/api/nlsql/session/${id}/choice`, {revision, ...(payload.choice || {})});
  throw new Error('未知操作。');
}

function selectedDimensions() {
  const values = [...$('dimension').selectedOptions].map(option => option.value).filter(value => value !== 'none');
  return [...new Set(values)].slice(0, 2);
}
function updateDimensions() {
  const metric = $('metric').value;
  const previous = selectedDimensions().filter(key => allowed[metric].includes(key));
  $('dimension').replaceChildren(...allowed[metric].filter(key => key !== 'none').map(key => new Option(dimensions[key], key)));
  for (const option of $('dimension').options) option.selected = previous.includes(option.value);
  if (!previous.length && $('dimension').options.length) $('dimension').options[0].selected = true;
}
function buildQuestion() {
  const metric = $('metric').value, start = $('start').value, end = $('end').value, groups = selectedDimensions();
  dayOffset(start, 0); dayOffset(end, 0);
  if (start > end) throw new Error('结束日期不能早于开始日期。');
  const period = start === end ? cnDate(start) : `${cnDate(start)}至${cnDate(end)}`;
  const phrasing = {
    gmv: '成交额，成交订单实付金额之和',
    order_count: '订单量，成交订单笔数',
    avg_order_amount: '客单价，成交额除以成交单量',
    refund_rate: '退款率，退款单量除以订单量',
    refund_orders: '退款单量，当日发起退款的订单笔数',
    after_sale_orders: '售后单量，售后申请单数',
    refund_amount: '退款金额，售后单申请退款金额',
    refund_completion_rate: '退款完成率，审批通过量除以售后单量',
    active_buyers: '下单买家数，区间内下过单的去重买家',
    category_gmv: '品类GMV，该品类成交额',
    category_gmv_share: '品类GMV占比，品类成交额除以商城成交额',
    physical_order_count: '实物订单量，实物商品成交单数',
    freight_income: '运费收入，江浙沪包邮为 0',
    avg_freight_per_order: '单均运费，运费收入除以实物单数',
    physical_refund_rate: '实物退款率，实物退款单量除以实物成交单量',
    card_refund_apply_cnt: '权益卡退款申请量',
    card_refund_approved_cnt: '权益卡退款通过量，核销后不可退款',
    card_refund_amount: '权益卡退款金额，仅未核销申请',
    card_refund_approve_rate: '权益卡退款通过率，通过量除以申请量',
    card_redeemed_reject_cnt: '权益卡核销后拒退量',
  };
  const label = groups.length ? `${groups.map(key => dimensions[key]).join('、')}统计` : '汇总';
  $('question').value = `${period}，${label}${phrasing[metric]}。`;
}
function unit(metric) {
  if (['gmv','avg_order_amount','refund_amount','category_gmv','freight_income','avg_freight_per_order','card_refund_amount'].includes(metric)) return '金额单位：元';
  if (['refund_rate','refund_completion_rate','category_gmv_share','physical_refund_rate','card_refund_approve_rate'].includes(metric)) return '比例（0—1）';
  if (['active_buyers'].includes(metric)) return '数量单位：人';
  return '数量单位：单';
}
function entry(key, value) {
  const row = document.createElement('div'), dt = document.createElement('dt'), dd = document.createElement('dd');
  dt.textContent = key; dd.textContent = value; row.append(dt, dd); return row;
}
function render() {
  $('empty-state').hidden = !!session;
  $('session-view').hidden = !session;
  $('result-panel').hidden = true;
  if (!session) { $('stage-badge').textContent = '等待提问'; return; }

  localStorage.setItem('ecommerce.session', session.id);
  const stages = {pending:'解析中',checking:'解析中',confirm:'待确认',clarify:'待补充',approved:'执行中',executing:'执行中',chosen:'待确认',done:'已完成',cancelled:'已取消',reject:'不支持',error:'处理失败'};
  $('stage-badge').textContent = stages[session.stage] || '处理中';
  $('reason').textContent = session.reason || '';

  const plan = session.decision && session.decision.plan, card = $('plan-card');
  card.replaceChildren();
  if (plan) {
    let end = plan.end;
    if (end && plan.end_inclusive === false) end = dayOffset(end, -1);
    const groupText = (plan.dimensions && plan.dimensions.length)
      ? plan.dimensions.map(key => dimensions[key] || key).join('、')
      : '合计（不分组）';
    card.append(
      entry('指标口径', labels[plan.metric] || '待选择'),
      entry('时间范围', plan.start && end ? `${plan.start} 至 ${end}（含末日）` : '待补充'),
      entry('分组', groupText),
      entry('单位', unit(plan.metric)),
    );
    if (plan.city) card.append(entry('城市', plan.city));
    if (plan.cities && plan.cities.length) card.append(entry('多城市', plan.cities.join('、')));
    if (plan.category) card.append(entry('品类', categories[plan.category] || plan.category));
    if (plan.freight_zone) card.append(entry('运费区', freightZones[plan.freight_zone] || plan.freight_zone));
  }
  $('warnings').replaceChildren(...(session.warnings || []).map(text => {
    const li = document.createElement('li'); li.textContent = text; return li;
  }));
  $('confirm-actions').hidden = !['confirm','clarify'].includes(session.stage);
  $('confirm').hidden = session.stage !== 'confirm';
  $('clarify-form').hidden = session.stage !== 'clarify';
  $('edit-panel').hidden = !['confirm','clarify'].includes(session.stage);

  const missing = (session.decision && session.decision.missing_fields) || [];
  $('choice-metric-label').hidden = !missing.includes('metric');
  $('choice-dates').hidden = !missing.includes('date');
  $('choice-start').required = missing.includes('date');
  $('choice-end').required = missing.includes('date');
  if (session.stage === 'clarify') {
    $('choice-metric').value = (plan && plan.metric) || 'gmv';
    $('choice-start').value = (plan && plan.start) || $('start').value;
    const endValue = plan && plan.end ? (plan.end_inclusive === false ? dayOffset(plan.end, -1) : plan.end) : $('end').value;
    $('choice-end').value = endValue;
    if (missing.some(key => !['metric','date'].includes(key))) $('edit-panel').open = true;
  }
  $('session-meta').textContent = `会话 ${session.id.slice(0,8)} · 确认卡版本 ${session.revision}`;
  if (session.stage === 'done') renderResults();
}
function renderResults() {
  $('result-panel').hidden = false;
  const plan = session.decision.plan, rows = session.rows || [], dims = plan.dimensions || [];
  $('result-unit').textContent = unit(plan.metric);
  const host = $('results'); host.replaceChildren();
  if (!rows.length) {
    const p = document.createElement('p'); p.textContent = '这个时间范围内没有记录。'; host.append(p); return;
  }
  const table = document.createElement('table'), head = document.createElement('thead'), tr = document.createElement('tr');
  for (const text of [...dims.map(key => dimensions[key] || key), '数值']) {
    const th = document.createElement('th'); th.scope = 'col'; th.textContent = text; tr.append(th);
  }
  head.append(tr); table.append(head);
  const body = document.createElement('tbody');
  for (const row of rows) {
    const tr = document.createElement('tr');
    for (const value of row) {
      const td = document.createElement('td');
      td.textContent = value === null || value === undefined ? '—' : String(value);
      tr.append(td);
    }
    body.append(tr);
  }
  table.append(body); host.append(table);
}
async function respond(action, payload = {}) {
  if (!session) throw new Error('请先提问。');
  session = await sendAction(action, payload);
  render();
}

$('metric').addEventListener('change', updateDimensions);
$('build-question').addEventListener('click', () => { try { buildQuestion(); notice(''); } catch (e) { notice(e.message); } });
$('question-form').addEventListener('submit', event => {
  event.preventDefault();
  perform(async () => {
    const question = $('question').value.trim();
    if (!question) throw new Error('请填写问题。');
    session = await request('/api/nlsql/session', {question});
    render();
  });
});
$('confirm').addEventListener('click', () => perform(() => respond('confirm')));
$('cancel').addEventListener('click', () => perform(() => respond('cancel')));
$('reply-form').addEventListener('submit', event => {
  event.preventDefault();
  perform(async () => {
    const text = $('reply').value.trim();
    if (!text) throw new Error('请填写补充内容。');
    await respond('message', {text});
    $('reply').value = '';
  });
});
$('clarify-form').addEventListener('submit', event => {
  event.preventDefault();
  perform(async () => {
    const missing = session.decision.missing_fields || [];
    const choice = {};
    if (missing.includes('metric')) {
      const value = $('choice-metric').value;
      if (value === 'other') {
        $('edit-panel').open = true;
        $('reply').focus();
        throw new Error('请在“重新描述”中填写你的口径。');
      }
      choice.metric = value;
    }
    if (missing.includes('date')) {
      const start = $('choice-start').value, end = $('choice-end').value;
      dayOffset(start, 0);
      if (start > end) throw new Error('结束日期不能早于开始日期。');
      choice.start = start;
      choice.end = dayOffset(end, 1);
    }
    if (!Object.keys(choice).length) throw new Error('请在“重新描述”中补充所需条件。');
    await respond('choice', {choice});
  });
});
$('new-session').addEventListener('click', () => {
  session = null; localStorage.removeItem('ride.session'); notice(''); render();
});
document.querySelectorAll('a[href="/analysis"]').forEach(link => link.addEventListener('click', () => {
  const question = $('question').value.trim();
  if (question) link.href = '/analysis?q=' + encodeURIComponent(question);
}));
document.querySelectorAll('nav a[href^="#"]').forEach(link => link.addEventListener('click', event => {
  const target = document.querySelector(link.getAttribute('href'));
  if (!target) return;
  event.preventDefault();
  target.scrollIntoView({behavior:'smooth', block:'start'});
  document.querySelectorAll('nav a').forEach(item => item.classList.toggle('active', item === link));
}));

const examples = {
  gmv: ['gmv','day','2026-08-01','2026-08-31'],
  refund_rate: ['refund_rate','city','2026-08-01','2026-08-31'],
  after_sale_orders: ['after_sale_orders','month','2026-08-01','2026-09-30'],
};
document.querySelectorAll('[data-example]').forEach(button => button.addEventListener('click', () => {
  const [metric, dimension, start, end] = examples[button.dataset.example];
  $('metric').value = metric; updateDimensions();
  for (const option of $('dimension').options) option.selected = option.value === dimension;
  $('start').value = start; $('end').value = end;
  buildQuestion(); $('question').focus();
}));

$('download').addEventListener('click', () => {
  if (!session) return;
  const escape = value => {
    if (value === null || value === undefined) return '';
    if (typeof value === 'number') return String(value);
    const text = String(value);
    if (/^[=+@-]/.test(text)) return "'" + text;
    return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"','""') + '"' : text;
  };
  const plan = session.decision.plan;
  const headings = [...(plan.dimensions || []).map(key => dimensions[key] || key), '数值'];
  const csv = '\ufeff' + [headings, ...session.rows].map(row => row.map(escape).join(',')).join('\r\n');
  const url = URL.createObjectURL(new Blob([csv], {type:'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url; link.download = '电商售后问数结果.csv'; link.click();
  URL.revokeObjectURL(url);
});

(async () => {
  updateDimensions();
  for (const option of $('dimension').options) option.selected = option.value === 'day';
  $('choice-metric').replaceChildren(
    ...Object.entries(labels).map(([key, value]) => new Option(value, key)),
    new Option('都不是，重新描述', 'other'),
  );

  const params = new URLSearchParams(location.search);
  const preset = (params.get('q') || '').trim();
  if (preset) {
    $('question').value = preset;
    $('question-form').requestSubmit();
    return;
  }
  const id = localStorage.getItem('ecommerce.session');
  if (id) {
    try { session = await request('/api/nlsql/session/' + encodeURIComponent(id)); render(); }
    catch { localStorage.removeItem('ride.session'); }
  }
})();
