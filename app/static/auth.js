/* 前端统一 RBAC 层（零侵入）：
 * 1) 拦截 window.fetch，自动给同源请求注入 Authorization: Bearer <token>
 *    —— 现有所有 fetch 调用无需改动即可带 token
 * 2) 收到 401 → 清除 token 并跳转 /login（登录页自身除外，避免死循环）
 * 3) 元素级控制：给 DOM 元素加 data-rbac="admin,analyst"，无权限自动隐藏
 *    用法：window.Rbac.can('analyst') / window.Rbac.applyPermissions()
 * 后端兜底：前端只做体验优化，权限判定以服务端为准。
 */
(function () {
  if (window.__RBAC_PATCHED__) return;
  window.__RBAC_PATCHED__ = true;

  var TOKEN_KEY = 'ride_token';
  var ROLE_KEY = 'ride_role';
  var ROLE_LEVEL = { viewer: 1, operator: 2, analyst: 3, admin: 4 };

  // ---- 1. fetch 拦截：注入 token + 401 跳登录 ----
  var originalFetch = window.fetch;
  window.fetch = function (input, init) {
    init = init || {};
    var token = localStorage.getItem(TOKEN_KEY);
    if (token) {
      var url = typeof input === 'string' ? input : (input && input.url);
      var sameOrigin = !url || url.charAt(0) === '/' || url.indexOf(location.origin) === 0;
      if (sameOrigin) {
        var headers = init.headers;
        if (headers instanceof Headers) {
          if (!headers.has('Authorization')) headers.set('Authorization', 'Bearer ' + token);
        } else if (headers && typeof headers === 'object') {
          if (!headers['Authorization'] && !headers['authorization']) {
            headers['Authorization'] = 'Bearer ' + token;
          }
        } else {
          init.headers = { 'Authorization': 'Bearer ' + token };
        }
      }
    }
    return originalFetch.call(this, input, init).then(function (resp) {
      if (resp.status === 401 && location.pathname !== '/login') {
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(ROLE_KEY);
        location.href = '/login';
      }
      return resp;
    });
  };

  // ---- 2. Rbac 工具对象 ----
  window.Rbac = {
    token: function () { return localStorage.getItem(TOKEN_KEY); },

    role: function () {
      var r = localStorage.getItem(ROLE_KEY);
      if (!r) {
        try {
          var t = this.token();
          if (t) {
            var payload = JSON.parse(atob(t.split('.')[1]));
            r = payload.role;
            if (r) localStorage.setItem(ROLE_KEY, r);
          }
        } catch (e) { /* ignore */ }
      }
      return r;
    },

    /** 判断当前角色是否满足要求（支持逗号分隔或数组；高角色自动覆盖低角色） */
    can: function (roles) {
      var me = this.role();
      if (!me) return false;
      if (!roles) return true;
      var allowed = Array.isArray(roles) ? roles : String(roles).split(',');
      var myLevel = ROLE_LEVEL[me] || 0;
      for (var i = 0; i < allowed.length; i++) {
        var r = allowed[i].trim();
        if (!r) continue;
        if (r === me) return true;
        var needLevel = ROLE_LEVEL[r] || 0;
        if (needLevel > 0 && myLevel >= needLevel) return true;
      }
      return false;
    },

    /** 扫描 [data-rbac] 元素，无权限则隐藏 */
    applyPermissions: function () {
      var els = document.querySelectorAll('[data-rbac]');
      for (var i = 0; i < els.length; i++) {
        var need = els[i].getAttribute('data-rbac');
        if (!this.can(need)) els[i].style.display = 'none';
      }
    },

    /** 退出登录：清掉本地凭证并回到登录页 */
    logout: function () {
      localStorage.removeItem(TOKEN_KEY);
      localStorage.removeItem(ROLE_KEY);
      location.href = '/login';
    },

    init: function () {
      this.applyPermissions();
      var self = this;
      // 任何带 data-logout 的元素都能退出登录，页面无需各自重复实现
      var triggers = document.querySelectorAll('[data-logout]');
      for (var i = 0; i < triggers.length; i++) {
        triggers[i].addEventListener('click', function (event) {
          event.preventDefault();
          self.logout();
        });
      }
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { window.Rbac.init(); });
  } else {
    window.Rbac.init();
  }
})();
