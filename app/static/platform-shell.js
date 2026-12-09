(function () {
  'use strict';

  var ICONS = {
    home: '<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>',
    upload: '<path d="M12 16V3m-5 5 5-5 5 5M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/>',
    'shield-check': '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/><path d="m8.5 12 2.2 2.2 4.8-5"/>',
    'clipboard-list': '<path d="M9 5H6a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-3"/><rect x="9" y="3" width="6" height="4" rx="1"/><path d="M8 11h8m-8 4h8m-8 4h5"/>',
    'book-open': '<path d="M12 6c-2-2-5-2-9-1v14c4-1 7-1 9 1 2-2 5-2 9-1V5c-4-1-7-1-9 1zm0 0v14"/>',
    chart: '<path d="M4 20V10m6 10V4m6 16v-7m5 7H2"/>',
    'circle-help': '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 4 2c-1 .7-1.5 1-1.5 2.5M12 17h.01"/>',
    files: '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v5h5M10 13h5m-5 4h5"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    check: '<circle cx="12" cy="12" r="9"/><path d="m8 12 2.5 2.5L16 9"/>',
    trend: '<path d="m3 17 6-6 4 4 8-9m-6 0h6v6"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>'
  };

  var registry = null;
  var activeModule = 'overview';
  var cases = [];
  var reviewed = 0;
  var navigate = null;
  var clockTimer = null;

  function byId(id) { return document.getElementById(id); }
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (char) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char];
    });
  }
  function api(url) {
    return fetch(url).then(async function (response) {
      if (!response.ok) throw new Error('请求失败（' + response.status + '）');
      return response.json();
    });
  }
  function icon(name) {
    return '<svg viewBox="0 0 24 24" aria-hidden="true">' + (ICONS[name] || ICONS.home) + '</svg>';
  }
  function todoCount() {
    return cases.reduce(function (sum, item) {
      var run = item.latest_run || {};
      if (run.status !== 'done') return sum;
      return sum + Number(run.pending || item._pending || 0);
    }, 0);
  }
  function renderNav() {
    var nav = byId('platformNav');
    if (!nav || !registry) return;
    var groups = [];
    var visible = registry.modules.filter(function (module) { return !module.hidden; });
    visible.forEach(function (module) {
      if (groups.indexOf(module.group) < 0) groups.push(module.group);
    });
    nav.innerHTML = groups.map(function (group) {
      return '<div class="grp">' + esc(group) + '</div>' + visible.filter(function (module) {
        return module.group === group;
      }).map(function (module) {
        var active = module.id === activeModule;
        var badge = '';
        if (module.id === 'record-qc') badge = '<span class="cnt" id="navTodo">' + todoCount() + '</span>';
        if (module.id === 'records') badge = '<span class="cnt" id="navRecord">' + reviewed + '</span>';
        if (module.status === 'planned') badge = '<span class="planned-label">规划中</span>';
        return '<button type="button" data-nav="' + esc(module.route.view) + '" data-module="' + esc(module.id) + '"' +
          (module.path ? ' data-path="' + esc(module.path) + '"' : '') +
          (active ? ' class="active" aria-current="page"' : '') + '>' +
          '<span class="nav-icon">' + icon(module.icon) + '</span><span class="nav-label">' + esc(module.name) + '</span>' + badge + '</button>';
      }).join('');
    }).join('');
  }
  function renderIdentity(data) {
    byId('platformName').textContent = data.platform.name;
    byId('platformTitle').textContent = data.platform.title;
    byId('agentRole').textContent = data.agent.role_short || data.agent.role;
    byId('agentRole').title = data.agent.role;
    byId('agentOnline').textContent = data.agent.status === 'online' ? '智能体在线' : '智能体维护中';
    document.title = data.platform.name + ' · ' + data.platform.title;
  }
  function tick() {
    var now = new Date();
    var pad = function (value) { return String(value).padStart(2, '0'); };
    var clock = byId('clock');
    var updated = byId('sbClock');
    if (clock) clock.textContent = now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate()) + ' ' + pad(now.getHours()) + ':' + pad(now.getMinutes());
    if (updated) updated.textContent = '数据更新 ' + pad(now.getHours()) + ':' + pad(now.getMinutes());
  }
  function closeMobile() {
    document.body.classList.remove('sidebar-open');
    byId('sidebarToggle').setAttribute('aria-expanded', 'false');
  }
  function setupEvents() {
    var backdrop = byId('sidebarBackdrop');
    if (!backdrop) {
      backdrop = document.createElement('div');
      backdrop.className = 'sidebar-backdrop';
      backdrop.id = 'sidebarBackdrop';
      document.body.appendChild(backdrop);
    }
    backdrop.addEventListener('click', closeMobile);
    byId('sidebarToggle').addEventListener('click', function () {
      if (window.innerWidth <= 820) {
        var open = document.body.classList.toggle('sidebar-open');
        this.setAttribute('aria-expanded', String(open));
      } else {
        var collapsed = document.body.classList.toggle('sidebar-collapsed');
        this.setAttribute('aria-expanded', String(!collapsed));
      }
    });
    byId('platformNav').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-module]');
      if (!button) return;
      closeMobile();
      if (navigate) navigate(button);
    });
    window.addEventListener('resize', function () {
      if (window.innerWidth > 820) closeMobile();
    });
  }
  async function loadIdentity() {
    try {
      var response = await api('/api/auth/me');
      var user = response.user;
      if (user) {
        var role = {admin: '系统管理员', qc: '质控医师', viewer: '查看人员'}[user.role] || user.role;
        byId('currentUser').textContent = (user.display_name || user.username || '当前用户') + ' · ' + role;
      }
    } catch (error) {
      byId('currentUser').textContent = '当前用户';
    }
  }
  async function init(options) {
    options = options || {};
    activeModule = options.activeModule || 'overview';
    navigate = options.navigate || null;
    setupEvents();
    loadIdentity();
    tick();
    if (clockTimer) clearInterval(clockTimer);
    clockTimer = setInterval(tick, 1000);
    try {
      registry = await api('/api/platform');
      renderIdentity(registry);
      renderNav();
    } catch (error) {
      if (window.toast) window.toast('平台模块加载失败：' + error.message);
    }
    if (options.cases) {
      try {
        var caseData = await api('/api/cases');
        setCaseData(caseData.cases || [], 0);
      } catch (error) { /* 侧栏计数不阻断业务页 */ }
    }
    try {
      var system = await api('/api/system');
      byId('sysVer').textContent = system.name + ' v' + system.version;
    } catch (error) { /* 版本信息不阻断业务页 */ }
    return registry;
  }
  function setActive(moduleId) {
    activeModule = moduleId;
    document.querySelectorAll('#platformNav button').forEach(function (button) {
      var active = button.getAttribute('data-module') === moduleId;
      button.classList.toggle('active', active);
      if (active) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
  }
  function setCaseData(items, reviewCount) {
    cases = items || [];
    reviewed = Number(reviewCount || 0);
    var departments = cases.map(function (item) { return item.dept; }).filter(function (value, index, list) {
      return value && list.indexOf(value) === index;
    });
    if (departments.length === 1) byId('footScope').textContent = departments[0];
    renderNav();
    setActive(activeModule);
  }

  window.PlatformShell = {
    init: init,
    icon: icon,
    setActive: setActive,
    setCases: setCaseData,
    closeMobile: closeMobile,
    getRegistry: function () { return registry; }
  };
})();
