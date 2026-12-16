/* 管理者后台：账号列表、建号、改角色、启停、重置密码、删除。
 * 权限判定以服务端为准（相关接口全部 require_roles("admin")），
 * 前端只负责隐藏入口、把 403 原因说清楚。
 */
const $ = id => document.getElementById(id);

const FALLBACK_ROLES = [
  { value: 'admin', label: '管理员' },
  { value: 'analyst', label: '分析师' },
  { value: 'operator', label: '运营' },
  { value: 'viewer', label: '只读查看者' },
];
const ROLE_LABEL = { admin: '管理员', analyst: '分析师', operator: '运营', viewer: '只读查看者' };

let roleOptions = FALLBACK_ROLES.slice();
let currentUsername = '';

function roleLabel(role) {
  return ROLE_LABEL[role] || role || '未知角色';
}

function decodeUsername() {
  try {
    const token = localStorage.getItem('ride_token') || '';
    const payload = JSON.parse(atob((token.split('.')[1] || '').replace(/-/g, '+').replace(/_/g, '/')));
    return payload.username || '';
  } catch (e) {
    return '';
  }
}

async function api(path, options) {
  const res = await fetch(path, options);
  let data = null;
  try { data = await res.json(); } catch (e) { /* 空响应体 */ }
  if (!res.ok) {
    // 全局 HTTPException 处理器返回 {message}，校验错误返回 {detail:[...]}
    const detail = (data && (data.message || data.detail)) || '';
    let message = '';
    if (Array.isArray(detail)) {
      message = detail.map(d => d && d.msg).filter(Boolean).join('；');
    } else if (typeof detail === 'string') {
      message = detail;
    }
    if (!message) message = '请求失败（HTTP ' + res.status + '）';
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }
  return data;
}

function showNotice(text, kind) {
  const box = $('admin-notice');
  box.textContent = text;
  box.className = 'admin-notice' + (kind === 'error' ? ' is-error' : kind === 'warn' ? ' is-warn' : '');
  box.hidden = false;
}

function formatTime(value) {
  if (!value) return '从未登录';
  return String(value).replace('T', ' ').slice(0, 16);
}

function showDenied(role) {
  $('admin-console').hidden = true;
  $('admin-denied').hidden = false;
  $('denied-role').textContent = role ? '当前角色：' + roleLabel(role) : '未登录';
  $('denied-detail').textContent = role
    ? '管理者后台只对「管理员」开放。你当前的角色是「' + roleLabel(role) + '」，分析工作台可照常使用；'
      + '如需管理账号与权限，请联系管理员调整角色，或用管理员账号重新登录。'
    : '没有检测到有效的登录状态，请先用管理员账号登录后再进入。';
}

function buildRoleSelect() {
  const select = $('new-role');
  select.textContent = '';
  roleOptions.forEach(opt => {
    const option = document.createElement('option');
    option.value = opt.value;
    option.textContent = opt.label;
    select.appendChild(option);
  });
  select.value = 'viewer';
}

function smallButton(text, danger) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'admin-btn' + (danger ? ' is-danger' : '');
  btn.textContent = text;
  return btn;
}

function renderRows(users) {
  const tbody = $('admin-rows');
  tbody.textContent = '';
  users.forEach(user => tbody.appendChild(buildRow(user)));
  $('admin-empty').hidden = users.length > 0;
  $('admin-count').textContent = users.length + ' 个账号';
}

function buildRow(user) {
  const isMe = user.username === currentUsername;
  const tr = document.createElement('tr');
  if (isMe) tr.className = 'is-me';

  // 账号
  const tdUser = document.createElement('td');
  const name = document.createElement('span');
  name.className = 'admin-name';
  name.textContent = user.username;
  if (isMe) {
    const tag = document.createElement('span');
    tag.className = 'admin-self';
    tag.textContent = '当前账号';
    name.appendChild(tag);
  }
  const uid = document.createElement('span');
  uid.className = 'admin-sub';
  uid.textContent = '#' + user.id;
  tdUser.append(name, uid);

  // 姓名 / 邮箱
  const tdInfo = document.createElement('td');
  const fullName = document.createElement('span');
  fullName.className = 'admin-name';
  fullName.textContent = user.full_name || '—';
  const email = document.createElement('span');
  email.className = 'admin-sub';
  email.textContent = user.email || '—';
  tdInfo.append(fullName, email);

  // 角色
  const tdRole = document.createElement('td');
  const select = document.createElement('select');
  select.className = 'admin-role';
  select.setAttribute('aria-label', user.username + ' 的角色');
  roleOptions.forEach(opt => {
    const option = document.createElement('option');
    option.value = opt.value;
    option.textContent = opt.label;
    if (opt.value === user.role) option.selected = true;
    select.appendChild(option);
  });
  select.disabled = isMe;
  if (isMe) select.title = '不能修改当前登录账号的角色';
  select.addEventListener('change', async () => {
    const previous = user.role;
    select.disabled = true;
    try {
      const updated = await api('/api/auth/users/' + user.id, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role: select.value }),
      });
      showNotice('已把 ' + user.username + ' 的角色改为「' + roleLabel(updated.role) + '」，新权限立即生效。');
      loadUsers();
    } catch (e) {
      select.value = previous;
      select.disabled = isMe;
      showNotice('修改 ' + user.username + ' 的角色失败：' + e.message, 'error');
    }
  });
  tdRole.appendChild(select);

  // 状态
  const tdState = document.createElement('td');
  const state = document.createElement('span');
  state.className = 'admin-state' + (user.is_active ? '' : ' is-off');
  state.textContent = user.is_active ? '启用' : '已禁用';
  tdState.appendChild(state);

  // 最近登录
  const tdLogin = document.createElement('td');
  tdLogin.textContent = formatTime(user.last_login);

  // 操作
  const tdActions = document.createElement('td');
  const actions = document.createElement('div');
  actions.className = 'admin-actions';

  const toggle = smallButton(user.is_active ? '禁用' : '启用');
  toggle.addEventListener('click', () => toggleActive(user));
  actions.appendChild(toggle);

  const reset = smallButton('重置密码');
  reset.addEventListener('click', () => startResetPassword(user, tdActions));
  actions.appendChild(reset);

  if (!isMe) {
    const remove = smallButton('删除', true);
    remove.addEventListener('click', () => removeUser(user));
    actions.appendChild(remove);
  }
  tdActions.appendChild(actions);

  tr.append(tdUser, tdInfo, tdRole, tdState, tdLogin, tdActions);
  return tr;
}

function startResetPassword(user, cell) {
  cell.textContent = '';
  const wrap = document.createElement('div');
  wrap.className = 'admin-reset';

  const input = document.createElement('input');
  input.type = 'text';
  input.placeholder = '新密码（至少 6 位）';
  input.autocomplete = 'off';

  const ok = smallButton('确认重置');
  const cancel = smallButton('取消');

  ok.addEventListener('click', async () => {
    const pwd = input.value.trim();
    if (pwd.length < 6) {
      showNotice('新密码至少 6 位。', 'warn');
      return;
    }
    ok.disabled = true;
    try {
      const data = await api('/api/auth/users/' + user.id + '/password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_password: pwd }),
      });
      showNotice((data && data.message) || ('账号 ' + user.username + ' 的密码已重置'));
      loadUsers();
    } catch (e) {
      ok.disabled = false;
      showNotice('重置密码失败：' + e.message, 'error');
    }
  });

  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      ok.click();
    }
  });
  cancel.addEventListener('click', loadUsers);

  wrap.append(input, ok, cancel);
  cell.appendChild(wrap);
  input.focus();
}

async function toggleActive(user) {
  const next = !user.is_active;
  if (!next && !window.confirm('禁用后 ' + user.username + ' 将无法登录，已登录的请求也会被拒。确定禁用？')) {
    return;
  }
  try {
    await api('/api/auth/users/' + user.id, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_active: next }),
    });
    showNotice('已' + (next ? '启用' : '禁用') + '账号 ' + user.username + '。');
    loadUsers();
  } catch (e) {
    showNotice('操作失败：' + e.message, 'error');
  }
}

async function removeUser(user) {
  if (!window.confirm('删除账号 ' + user.username + '？该账号的登录与 API 密钥会一并失效，且不可撤销。')) {
    return;
  }
  try {
    const data = await api('/api/auth/users/' + user.id, { method: 'DELETE' });
    showNotice((data && data.message) || ('账号 ' + user.username + ' 已删除'));
    loadUsers();
  } catch (e) {
    showNotice('删除失败：' + e.message, 'error');
  }
}

async function loadUsers() {
  try {
    const users = await api('/api/auth/users');
    renderRows(Array.isArray(users) ? users : []);
  } catch (e) {
    if (e.status === 403) {
      showDenied((window.Rbac && window.Rbac.role && window.Rbac.role()) || '');
      return;
    }
    $('admin-count').textContent = '加载失败';
    showNotice('加载账号列表失败：' + e.message, 'error');
  }
}

async function createUser(event) {
  event.preventDefault();
  const payload = {
    username: $('new-username').value.trim(),
    full_name: $('new-fullname').value.trim() || null,
    email: $('new-email').value.trim(),
    password: $('new-password').value,
    role: $('new-role').value,
  };
  if (!payload.username || !payload.email) {
    showNotice('请填写账号和邮箱。', 'warn');
    return;
  }
  if (payload.password.length < 6) {
    showNotice('初始密码至少 6 位。', 'warn');
    return;
  }

  const button = $('admin-create-submit');
  button.disabled = true;
  button.textContent = '创建中…';
  try {
    const created = await api('/api/auth/users', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    $('admin-create-form').reset();
    $('new-role').value = 'viewer';
    showNotice('账号 ' + created.username + '（' + roleLabel(created.role) + '）已创建，初始密码：' + payload.password);
    loadUsers();
  } catch (e) {
    showNotice('创建账号失败：' + e.message, 'error');
  } finally {
    button.disabled = false;
    button.textContent = '创建账号';
  }
}

async function init() {
  currentUsername = decodeUsername();
  const role = (window.Rbac && window.Rbac.role && window.Rbac.role()) || '';

  if (role !== 'admin') {
    showDenied(role);
    return;
  }

  try {
    const roles = await api('/api/auth/roles');
    if (Array.isArray(roles) && roles.length) roleOptions = roles;
  } catch (e) {
    if (e.status === 403) {
      showDenied(role);
      return;
    }
    // 角色字典拿不到时用内置文案兜底，不影响主流程
  }

  buildRoleSelect();
  $('admin-console').hidden = false;
  $('admin-refresh').addEventListener('click', loadUsers);
  $('admin-create-form').addEventListener('submit', createUser);
  loadUsers();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
