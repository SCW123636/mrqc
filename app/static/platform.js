(function () {
  'use strict';

  var registry = null;
  var activeModule = 'overview';
  var selectedModule = 'quality-analytics';
  var suppressUrl = false;
  var casesError = null;
  var contracts = [];
  var contractsError = null;

  var VIEW_META = {
    overview: {module: 'overview', title: '智能体首页'},
    intake: {module: 'intake', title: '病历接入'},
    todo: {module: 'record-qc', title: '病历质控'},
    problems: {module: 'record-qc', title: '病历问题清单'},
    detail: {module: 'record-qc', title: '病历质控详情'},
    records: {module: 'records', title: '整改记录'},
    rules: {module: 'qc-rules', title: '病历规则制定'},
    modules: {module: selectedModule, title: '科室质量分析'},
    help: {module: 'help', title: '使用说明'},
    settings: {module: 'settings', title: '系统设置'}
  };

  function icon(name) {
    return window.PlatformShell.icon(name);
  }

  function moduleById(id) {
    if (!registry) return null;
    return registry.modules.filter(function (m) { return m.id === id; })[0] || null;
  }

  function stateFor(c) {
    if (c.visit_status === 'archived') return {key: 'archived', text: '已归档', cls: 'ok'};
    var state = caseState(c);
    var run = c.latest_run || {};
    if (run.status === 'done' && c._pending == null && run.pending === 0) {
      return {key: 'done', text: '已通过', cls: 'ok'};
    }
    return state;
  }

  function snapshot() {
    var total = S.cases.length;
    var todo = 0, doing = 0, passed = 0, scored = [];
    S.cases.forEach(function (c) {
      var state = stateFor(c);
      if (state.key === 'todo') todo++;
      if (state.key === 'doing') doing++;
      var score = c._score == null ? (c.latest_run || {}).score : c._score;
      if ((c.latest_run || {}).status === 'done' && score != null) {
        scored.push(Number(score));
        if (Number(score) >= 80) passed++;
      }
    });
    var rate = scored.length ? (passed / scored.length * 100).toFixed(1) : '—';
    var reviewed = 0;
    Object.keys(S.results).forEach(function (rid) {
      (S.results[rid].findings || []).forEach(function (f) {
        if (f.review_status && f.review_status !== 'pending') reviewed++;
      });
    });
    return {total: total, todo: todo, doing: doing, rate: rate, reviewed: reviewed};
  }

  function recentRows(limit) {
    var recent = S.cases.slice().sort(function (a, b) {
      return String(b.created_at || '').localeCompare(String(a.created_at || ''));
    }).slice(0, limit || 5);
    if (!recent.length) {
      return '<tr><td colspan="5" class="compact-empty">暂无病历任务，接入第一份病历后即可开始质控。</td></tr>';
    }
    return recent.map(function (c) {
      var state = stateFor(c);
      var score = c._score == null ? (c.latest_run || {}).score : c._score;
      var action = state.key === 'doing' ? 'progress' : (state.key === 'collecting' ? 'intake' : (state.key === 'ready' ? 'run' : 'open'));
      var label = {progress: '查看进度', intake: '继续接入', run: '开始质控', open: '查看详情'}[action];
      return '<tr data-open-case="' + esc(c.id) + '">' +
        '<td>' + esc(c.patient_name || '未命名病历') + '</td>' +
        '<td class="num">' + esc(c.visit_no || c.record_no || c.id.slice(-8)) + '</td>' +
        '<td><span class="st ' + state.cls + '">' + esc(state.text) + '</span></td>' +
        '<td class="score" style="color:' + scoreColor(c._grade || (c.latest_run || {}).grade) + '">' + (score == null ? '—' : score) + '</td>' +
        '<td><button class="sm ' + (action === 'open' ? '' : 'primary') + '" data-case-action="' + action + '" data-case-id="' + esc(c.id) + '">' + label + '</button></td></tr>';
    }).join('');
  }

  function contractState(item) {
    if (item.status === 'failed') return {key: 'failed', text: '审核失败', cls: 'arch'};
    if (item.status !== 'done') return {key: 'running', text: '审核中', cls: 'doing'};
    var stats = (item.result || {}).review_stats;
    var pending = stats ? Number(stats.pending || 0) : Number(item.finding_count || 0);
    if (pending > 0) return {key: 'todo', text: '待复核', cls: 'todo'};
    return {key: 'done', text: '已完成', cls: 'ok'};
  }

  function contractSnapshot() {
    var total = contracts.length, todo = 0, high = 0, scores = [];
    contracts.forEach(function (item) {
      if (contractState(item).key === 'todo') todo++;
      high += Number(((item.result || {}).counts || {}).high || 0);
      if (item.completion_score != null) scores.push(Number(item.completion_score));
    });
    var avg = scores.length ? Math.round(scores.reduce(function (a, b) { return a + b; }, 0) / scores.length) : null;
    return {total: total, todo: todo, high: high, avg: avg};
  }

  function contractRows(limit) {
    var recent = contracts.slice().sort(function (a, b) {
      return String(b.created_at || '').localeCompare(String(a.created_at || ''));
    }).slice(0, limit || 5);
    if (!recent.length) {
      return '<tr><td colspan="5" class="compact-empty">暂无合同审核记录，上传第一份合同后即可开始审核。</td></tr>';
    }
    return recent.map(function (item) {
      var state = contractState(item);
      var counts = (item.result || {}).counts || {};
      var risk = item.status === 'done'
        ? '<span class="st ' + (counts.high ? 'todo' : (counts.medium ? 'doing' : 'ok')) + '">' + esc(item.risk_level || '常规复核') + '</span>'
        : '<span class="st arch">—</span>';
      var action = state.key === 'running' ? '查看进度' : '查看审核';
      return '<tr data-open-contract="' + esc(item.id) + '">' +
        '<td title="' + esc(item.filename) + '">' + esc(item.filename || '未命名合同') + '</td>' +
        '<td>' + esc(item.contract_type || '未分类') + '</td>' +
        '<td><span class="st ' + state.cls + '">' + esc(state.text) + '</span></td>' +
        '<td>' + risk + '</td>' +
        '<td><button class="sm primary" data-contract-action="' + esc(item.id) + '">' + action + '</button></td></tr>';
    }).join('');
  }

  function recordCard(stats) {
    return '<section class="panel biz-card"><div class="biz-head"><span class="biz-icon">' + icon('shield-check') + '</span>' +
      '<div class="biz-title"><h3>病历质控</h3></div>' +
      '<div class="biz-actions"><button onclick="platformNavigate(\'rules\')">规则制定</button>' +
      '<button class="primary" onclick="platformNavigate(\'todo\')">进入病历质控</button></div></div>' +
      '<div class="biz-kpis">' +
      '<div class="biz-kpi"><div class="k">病历任务</div><div class="v">' + stats.total + '<small>份</small></div></div>' +
      '<div class="biz-kpi warn"><div class="k">待整改</div><div class="v">' + stats.todo + '<small>份</small></div></div>' +
      '<div class="biz-kpi"><div class="k">质控中</div><div class="v">' + stats.doing + '<small>份</small></div></div>' +
      '<div class="biz-kpi ok"><div class="k">合格率（≥80分）</div><div class="v">' + stats.rate + (stats.rate === '—' ? '' : '<small>%</small>') + '</div></div></div>' +
      '<table class="recent-table biz-table"><colgroup><col style="width:24%"><col style="width:22%"><col style="width:18%"><col style="width:12%"><col style="width:24%"></colgroup>' +
      '<thead><tr><th>病历</th><th>就诊号</th><th>状态</th><th>得分</th><th>操作</th></tr></thead><tbody>' + recentRows(5) + '</tbody></table>' +
      '<div class="biz-foot"><span>共 ' + stats.total + ' 份病历</span>' +
      '<button class="text-link" onclick="platformNavigate(\'todo\')">查看全部 →</button></div></section>';
  }

  function contractCard(stats) {
    var body = contractsError
      ? '<tr><td colspan="5" class="compact-empty">合同数据加载失败：' + esc(contractsError.message) + '</td></tr>'
      : contractRows(5);
    return '<section class="panel biz-card"><div class="biz-head"><span class="biz-icon">' + icon('clipboard-list') + '</span>' +
      '<div class="biz-title"><h3>合同审核</h3></div>' +
      '<div class="biz-actions"><button onclick="location.href=\'/contracts?view=rules\'">规则制定</button>' +
      '<button class="primary" onclick="location.href=\'/contracts\'">进入合同审核</button></div></div>' +
      '<div class="biz-kpis">' +
      '<div class="biz-kpi"><div class="k">审核任务</div><div class="v">' + stats.total + '<small>份</small></div></div>' +
      '<div class="biz-kpi warn"><div class="k">待复核</div><div class="v">' + stats.todo + '<small>份</small></div></div>' +
      '<div class="biz-kpi bad"><div class="k">高风险提示</div><div class="v">' + stats.high + '<small>项</small></div></div>' +
      '<div class="biz-kpi ok"><div class="k">要素完整度</div><div class="v">' + (stats.avg == null ? '—' : stats.avg + '<small>%</small>') + '</div></div></div>' +
      '<table class="recent-table biz-table"><colgroup><col style="width:30%"><col style="width:18%"><col style="width:18%"><col style="width:18%"><col style="width:16%"></colgroup>' +
      '<thead><tr><th>合同</th><th>类型</th><th>状态</th><th>风险</th><th>操作</th></tr></thead><tbody>' + body + '</tbody></table>' +
      '<div class="biz-foot"><span>共 ' + stats.total + ' 份合同</span>' +
      '<button class="text-link" onclick="location.href=\'/contracts\'">查看全部 →</button></div></section>';
  }

  function renderOverview() {
    var box = byId('overviewContent');
    if (!box) return;
    if (casesError) {
      box.innerHTML = '<div class="panel compact-empty">任务数据加载失败：' + esc(casesError.message) +
        '<br><button style="margin-top:12px" onclick="loadCases()">重新加载</button></div>';
      return;
    }
    box.innerHTML = '<div class="overview-biz">' + recordCard(snapshot()) + contractCard(contractSnapshot()) + '</div>';
  }

  function renderIntake() {
    var box = byId('intakeContent');
    if (!box) return;
    if (casesError) {
      box.innerHTML = '<div class="panel compact-empty">归集数据加载失败：' + esc(casesError.message) + '</div>';
      return;
    }
    var collecting = S.cases.filter(function (c) { return stateFor(c).key === 'collecting'; });
    var rows = collecting.length ? collecting.map(function (c) {
      return '<tr data-intake-case="' + esc(c.id) + '"><td>' + esc(c.patient_name || '待补充姓名') + '</td>' +
        '<td class="num">' + esc(c.visit_no || c.id.slice(-8)) + '</td><td>' + esc(c.dept || '—') + '</td>' +
        '<td>' + fmtTime(c.created_at) + '</td><td><button class="primary sm" data-case-action="intake" data-case-id="' + esc(c.id) + '">继续接入</button></td></tr>';
    }).join('') : '<tr><td colspan="5" class="compact-empty">暂无归集中的就诊，可新建接入任务。</td></tr>';
    box.innerHTML =
      '<section class="panel"><div class="panel-head"><h3>归集中的就诊</h3><span>' + collecting.length + ' 条</span>' +
      '<button class="primary sm" style="margin-left:auto" onclick="openUpload()">接入病历</button></div>' +
      '<table class="recent-table"><colgroup><col style="width:20%"><col style="width:22%"><col style="width:20%"><col style="width:20%"><col style="width:18%"></colgroup>' +
      '<thead><tr><th>患者</th><th>就诊号</th><th>科室</th><th>建立时间</th><th>操作</th></tr></thead><tbody>' + rows + '</tbody></table></section>';
  }

  function renderModule() {
    var box = byId('moduleContent');
    if (!box) return;
    var module = moduleById(selectedModule);
    box.innerHTML = '<div class="module-detail"><span class="module-status">' +
      (module && module.status === 'planned' ? '规划中 · 尚未开放' : '功能模块') + '</span><h2>' +
      esc(module ? module.name : '功能模块') + '</h2></div>';
  }

  var SETTINGS_PRESETS = {
    bailian: {base: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen3.6-27b'},
    vllm: {base: 'http://127.0.0.1:8000/v1', model: 'qwen2.5-14b-instruct'},
    ollama: {base: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:14b'}
  };

  function settingsSourceText(s) {
    if (!s.has_key) return {text: '未配置 API Key · 内涵质控与合同模型复核不可用', cls: 'warn'};
    var source = s.key_source === 'env' ? '环境变量' : (s.key_source === 'settings' ? '本地设置文件' : '已配置');
    return {text: 'API Key 已配置（' + source + '）', cls: 'ok'};
  }

  function fillSettings(s) {
    byId('setBaseUrl').value = s.base_url || '';
    byId('setModel').value = s.model || '';
    byId('setTimeout').value = s.timeout || 150;
    byId('setRetries').value = s.retries == null ? 3 : s.retries;
    byId('setTemp').value = s.temperature == null ? 0 : s.temperature;
    var keyInput = byId('setKey');
    keyInput.value = '';
    keyInput.placeholder = s.has_key
      ? '已配置（' + (s.api_key_masked || '已保存') + '），留空保留'
      : '粘贴模型 API Key';
    var state = settingsSourceText(s);
    var badge = byId('settingsKeyState');
    badge.textContent = state.text;
    badge.className = 'settings-state ' + state.cls;
  }

  function renderSystemInfo(info) {
    var box = byId('settingsSysInfo');
    if (!box) return;
    var rows = [
      ['应用版本', info.version],
      ['Python', info.python],
      ['操作系统', info.os],
      ['CPU 架构', info.arch],
      ['模型接入', info.llm_enabled ? info.model : '未配置'],
      ['Base URL', info.base_url],
      ['数据目录', info.data_dir],
      ['登录鉴权', info.auth_enabled ? '已开启' : '免登录（演示）']
    ];
    box.innerHTML = rows.map(function (row) {
      return '<div><dt>' + esc(row[0]) + '</dt><dd>' + esc(row[1] == null ? '—' : String(row[1])) + '</dd></div>';
    }).join('');
  }

  async function renderSettings() {
    if (!byId('settingsForm')) return;
    var result = byId('settingsTestResult');
    result.textContent = '';
    result.className = 'settings-result';
    try {
      var res = await fetch('/api/settings').then(function (r) {
        if (!r.ok) throw new Error('读取配置失败（' + r.status + '）');
        return r.json();
      });
      fillSettings(res);
    } catch (error) {
      var badge = byId('settingsKeyState');
      badge.textContent = error.message;
      badge.className = 'settings-state warn';
    }
    try {
      var info = await fetch('/api/system/info').then(function (r) {
        if (!r.ok) throw new Error('读取系统信息失败（' + r.status + '）');
        return r.json();
      });
      renderSystemInfo(info);
    } catch (error) {
      byId('settingsSysInfo').innerHTML = '<div>' + esc(error.message) + '</div>';
    }
  }

  async function saveSettings(event) {
    if (event) event.preventDefault();
    var button = byId('saveSettingsBtn');
    var result = byId('settingsTestResult');
    button.disabled = true;
    result.className = 'settings-result';
    result.textContent = '正在保存…';
    try {
      var payload = {
        base_url: byId('setBaseUrl').value.trim(),
        model: byId('setModel').value.trim(),
        api_key: byId('setKey').value.trim(),
        timeout: Number(byId('setTimeout').value) || 150,
        retries: Number(byId('setRetries').value),
        temperature: Number(byId('setTemp').value) || 0
      };
      var saved = await fetch('/api/settings', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
      }).then(function (r) {
        return r.json().then(function (data) {
          if (!r.ok) throw new Error(data.detail || '保存失败');
          return data;
        });
      });
      fillSettings(saved);
      result.className = 'settings-result ok';
      result.textContent = '配置已保存并立即生效。';
      toast('模型配置已保存');
    } catch (error) {
      result.className = 'settings-result err';
      result.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function testSettings() {
    var button = byId('testSettingsBtn');
    var result = byId('settingsTestResult');
    button.disabled = true;
    result.className = 'settings-result';
    result.textContent = '正在连接模型服务…';
    try {
      var payload = {
        base_url: byId('setBaseUrl').value.trim(),
        model: byId('setModel').value.trim(),
        api_key: byId('setKey').value.trim(),
        timeout: Number(byId('setTimeout').value) || 0
      };
      var response = await fetch('/api/settings/test', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
      });
      var data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || '连接失败');
      result.className = 'settings-result ok';
      result.textContent = '连接成功：模型 ' + (data.model || '—') + '，耗时 ' + data.seconds + ' 秒。'
        + (data.reply ? ' 返回：' + data.reply : '');
    } catch (error) {
      result.className = 'settings-result err';
      result.textContent = '连接失败：' + error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function clearSettingsKey() {
    if (!confirm('确定清除本机保存的模型 API Key？清除后内涵质控与合同模型复核将不可用。')) return;
    var result = byId('settingsTestResult');
    try {
      var saved = await fetch('/api/settings', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({clear_key: true})
      }).then(function (r) {
        return r.json().then(function (data) {
          if (!r.ok) throw new Error(data.detail || '清除失败');
          return data;
        });
      });
      fillSettings(saved);
      result.className = 'settings-result ok';
      result.textContent = 'API Key 已清除。';
    } catch (error) {
      result.className = 'settings-result err';
      result.textContent = error.message;
    }
  }

  function setupSettingsEvents() {
    if (!byId('settingsForm')) return;
    byId('settingsForm').addEventListener('submit', saveSettings);
    byId('testSettingsBtn').addEventListener('click', testSettings);
    byId('clearKeyBtn').addEventListener('click', clearSettingsKey);
    document.querySelectorAll('[data-preset]').forEach(function (button) {
      button.addEventListener('click', function () {
        var preset = SETTINGS_PRESETS[button.getAttribute('data-preset')];
        if (!preset) return;
        byId('setBaseUrl').value = preset.base;
        byId('setModel').value = preset.model;
        byId('setKey').focus();
      });
    });
  }
  window.renderSettings = renderSettings;

  function setActiveNav(moduleId) {
    window.PlatformShell.setActive(moduleId);
  }

  function actionsFor(name) {
    if (name === 'overview') return '';
    if (name === 'intake') return '<button class="primary" onclick="openUpload()">接入病历</button>';
    if (name === 'todo') return '<button onclick="loadCases()">刷新</button><button onclick="platformNavigate(\'rules\')">规则制定</button><button class="primary" onclick="openUpload()">接入病历</button>';
    if (name === 'problems') return '<button onclick="backToTodo()">返回病历列表</button>';
    if (name === 'detail') return '<button onclick="backToProblems()">返回问题清单</button><button class="primary" onclick="openReport()">查看质控报告</button>';
    if (name === 'records') return '<button onclick="byId(\'btnExportRecords\').click()">导出 CSV</button>';
    if (name === 'rules') return '<button onclick="reloadRules()">刷新</button>';
    if (name === 'settings') return '<button onclick="renderSettings()">刷新</button>';
    return '';
  }

  function updateShell(name) {
    var meta = VIEW_META[name] || VIEW_META.overview;
    activeModule = name === 'modules' ? selectedModule : meta.module;
    var module = moduleById(activeModule);
    var title = meta.title;
    if (name === 'detail' && S.c) {
      title = '病历质控详情';
    }
    if (name === 'modules' && module) {
      title = module.name;
    }
    var head = byId('workspaceHead');
    if (head) head.hidden = name === 'overview';
    byId('workspaceTitle').textContent = title;
    byId('workspaceActions').innerHTML = actionsFor(name);
    setActiveNav(activeModule);
    if (name === 'overview') renderOverview();
    if (name === 'intake') renderIntake();
    if (name === 'modules') renderModule();
    if (name === 'settings') renderSettings();
  }

  function routeFromLocation() {
    var params = new URLSearchParams(location.search);
    var route = {
      view: params.get('view') || 'overview',
      action: params.get('action') || '',
      case: params.get('case') || '',
      module: params.get('module') || ''
    };
    var allowed = ['overview', 'intake', 'todo', 'records', 'rules', 'modules', 'help', 'settings', 'problems'];
    if (allowed.indexOf(route.view) < 0) route.view = 'overview';
    if (route.view === 'todo' && route.case) route.detail = true;
    if (route.module) selectedModule = route.module;
    return route;
  }

  function routeForView(name) {
    if (name === 'problems') return {view: 'problems', case: S.sel || '', module: 'record-qc'};
    if (name === 'detail') return {view: 'todo', detail: true, case: S.sel || '', module: 'record-qc'};
    if (name === 'modules') return {view: 'modules', module: selectedModule};
    var meta = VIEW_META[name] || VIEW_META.overview;
    return {view: meta.module === 'record-qc' ? 'todo' : name, module: meta.module};
  }

  function writeUrl(route, method) {
    var url = new URL(location.href);
    ['view', 'action', 'case', 'module'].forEach(function (key) { url.searchParams.delete(key); });
    url.searchParams.set('view', route.view || 'overview');
    if (route.module && route.view === 'modules') url.searchParams.set('module', route.module);
    if (route.action) url.searchParams.set('action', route.action);
    if (route.case) url.searchParams.set('case', route.case);
    history[method || 'pushState']({route: route}, '', url.pathname + url.search + url.hash);
  }

  async function openRouteCase(cid) {
    if (!cid) return;
    var c = S.cases.filter(function (item) { return item.id === cid; })[0];
    if (!c) await loadCases(true);
    c = S.cases.filter(function (item) { return item.id === cid; })[0];
    if (!c) {
      toast('未找到链接指定的病历');
      return;
    }
    suppressUrl = true;
    try {
      await openCase(cid);
      updateShell('detail');
    } finally {
      suppressUrl = false;
    }
  }

  function handleRoute(route) {
    if (route.view === 'modules') renderModule();
    if (route.action === 'upload') setTimeout(function () { openUpload(route.case || ''); }, 40);
    if (route.view === 'problems' && route.case) { showProblems(route.case); return; }
    if (route.case) openRouteCase(route.case);
  }

  function applyRoute(route, replace) {
    var standaloneModule = moduleById(route.module);
    if (standaloneModule && standaloneModule.path) {
      location.replace(standaloneModule.path);
      return;
    }
    selectedModule = route.module || selectedModule;
    suppressUrl = true;
    try {
      showView(route.view);
    } finally {
      suppressUrl = false;
    }
    updateShell(route.detail ? 'detail' : route.view);
    writeUrl(route, replace ? 'replaceState' : 'pushState');
    handleRoute(route);
  }

  window.platformNavigate = function (view, options) {
    options = options || {};
    var directModule = moduleById(view);
    if (directModule && directModule.path) {
      location.href = directModule.path;
      return;
    }
    var route = {
      view: view === 'record-qc' ? 'todo' : view,
      module: options.module || (view === 'record-qc' ? 'record-qc' : (VIEW_META[view] || {}).module) || '',
      action: options.action || '',
      case: options.case || '',
      detail: !!options.detail
    };
    applyRoute(route, !!options.replace);
  };

  window.platformOnViewChange = function (name) {
    if (suppressUrl) return;
    updateShell(name);
    writeUrl(routeForView(name), 'pushState');
  };

  window.platformAfterCases = function () {
    casesError = null;
    window.PlatformShell.setCases(S.cases, snapshot().reviewed);
    var current = $$('.view.active')[0];
    if (current && current.id === 'view-overview') renderOverview();
    if (current && current.id === 'view-intake') renderIntake();
  };

  window.platformAfterCasesError = function (error) {
    casesError = error;
    var current = $$('.view.active')[0];
    if (current && current.id === 'view-overview') renderOverview();
    if (current && current.id === 'view-intake') renderIntake();
  };

  function closeMobileNav() {
    window.PlatformShell.closeMobile();
  }

  function setupEvents() {
    document.addEventListener('click', function (event) {
      var action = event.target.closest('[data-case-action]');
      if (action) {
        event.stopPropagation();
        var cid = action.getAttribute('data-case-id');
        var act = action.getAttribute('data-case-action');
        if (act === 'progress') openProgress(cid);
        else if (act === 'intake') openUpload(cid);
        else if (act === 'run') startRun(cid);
        else openCase(cid);
        return;
      }
      var contractAction = event.target.closest('[data-contract-action]');
      if (contractAction) {
        event.stopPropagation();
        location.href = contractLink(contractAction.getAttribute('data-contract-action'));
        return;
      }
      var row = event.target.closest('[data-open-case]');
      if (row) openCaseEntry(row.getAttribute('data-open-case'));
      var contractRow = event.target.closest('[data-open-contract]');
      if (contractRow) location.href = contractLink(contractRow.getAttribute('data-open-contract'));
      var intake = event.target.closest('[data-intake-case]');
      if (intake) openUpload(intake.getAttribute('data-intake-case'));
    });

    window.addEventListener('popstate', function () {
      closeMobileNav();
      applyRoute(routeFromLocation(), true);
    });
  }

  function contractLink(id) {
    var item = contracts.filter(function (x) { return x.id === id; })[0];
    var view = item && item.status === 'done' ? '&view=problems' : '';
    return '/contracts?review=' + encodeURIComponent(id) + view;
  }

  async function loadContracts() {
    try {
      var data = await fetch('/api/contract-reviews').then(function (response) {
        if (!response.ok) throw new Error('请求失败（' + response.status + '）');
        return response.json();
      });
      contracts = data.reviews || [];
      contractsError = null;
    } catch (error) {
      contracts = [];
      contractsError = error;
    }
    var current = $$('.view.active')[0];
    if (current && current.id === 'view-overview') renderOverview();
  }

  async function boot() {
    setupEvents();
    setupSettingsEvents();
    registry = await window.PlatformShell.init({
      activeModule: 'overview',
      navigate: function (button) {
        var module = button.getAttribute('data-module');
        var path = button.getAttribute('data-path');
        if (path) { location.href = path; return; }
        if (module === 'quality-analytics') platformNavigate('modules', {module: module});
        else if (module === 'record-qc') platformNavigate('todo', {module: module});
        else if (module === 'intake') platformNavigate('intake', {module: module});
        else platformNavigate(button.getAttribute('data-nav'), {module: module});
      }
    });
    await loadCases(true);
    window.PlatformShell.setCases(S.cases, snapshot().reviewed);
    await loadContracts();
    applyRoute(routeFromLocation(), true);
    document.documentElement.setAttribute('data-platform-ready', 'true');
  }

  boot();
})();
