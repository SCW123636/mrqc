(function () {
  'use strict';

  var reviews = [];
  var selected = null;
  var sourceText = '';
  var taskFilter = 'contracts';
  var listQuery = '';
  var view = 'list';
  var ruleAuthoring = null;
  var riskSeverity = 'all';
  var riskReview = 'all';
  var activeFindingId = '';
  var pendingFindingId = '';
  var problemContext = '';
  var problemFindings = [];
  var problemSeverity = 'all';
  var activeTab = 'source';
  var selectionVersion = 0;
  var detailController = null;
  var pollTimer = null;
  var toastTimer = null;
  var reviewBusy = false;
  var allowedExtensions = ['.pdf', '.docx', '.txt', '.md'];
  function byId(id) { return document.getElementById(id); }
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (char) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char];
    });
  }
  function toast(message) {
    var box = byId('toast');
    box.textContent = message;
    box.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { box.classList.remove('show'); }, 3000);
  }
  async function api(url, options) {
    options = options || {};
    var response = await fetch(url, options);
    var body = {};
    try { body = await response.json(); } catch (error) { body = {}; }
    if (!response.ok) {
      var detail = body.detail;
      if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg; }).join('；');
      throw new Error(detail || ('请求失败（' + response.status + '）'));
    }
    return body;
  }
  function statusBadge(status) {
    var labels = { pending: '等待审核', running: '审核中', done: '审核完成', failed: '审核失败' };
    var classes = { pending: 'neutral', running: 'info', done: 'low', failed: 'high' };
    return '<span class="badge ' + (classes[status] || 'neutral') + '">' + esc(labels[status] || status) + '</span>';
  }
  function riskBadge(level) {
    var cls = level === '重点关注' ? 'high' : (level === '一般复核' ? 'medium' : 'info');
    return '<span class="badge ' + cls + '">' + esc(level || '待审核') + '</span>';
  }
  function severityBadge(severity) {
    var labels = { high: '高风险', medium: '中风险', low: '低风险' };
    return '<span class="badge ' + esc(severity) + '">' + esc(labels[severity] || severity) + '</span>';
  }
  function modeLabel(mode) {
    return mode === 'hybrid' ? '规则+模型' : '仅规则';
  }
  function fileType(filename) {
    var match = String(filename || '').match(/\.([^.]+)$/);
    return match ? match[1].slice(0, 4).toUpperCase() : 'FILE';
  }
  function formatDate(value) {
    if (!value) return '—';
    return String(value).replace('T', ' ').slice(0, 16);
  }
  function formatSize(value) {
    if (!value) return '';
    return value >= 1024 * 1024 ? (value / 1024 / 1024).toFixed(1) + ' MB' : Math.max(1, Math.round(value / 1024)) + ' KB';
  }
  function reviewStats(item) {
    if (item.result && item.result.review_stats) return item.result.review_stats;
    var findings = item.findings || [];
    if (findings.length) {
      return {
        pending: findings.filter(function (finding) { return finding.review_status === 'pending'; }).length,
        confirmed: findings.filter(function (finding) { return finding.review_status === 'confirmed'; }).length,
        rejected: findings.filter(function (finding) { return finding.review_status === 'rejected'; }).length
      };
    }
    var counts = (item.result || {}).counts || {};
    return { pending: Number(item.finding_count || counts.total || 0), confirmed: 0, rejected: 0 };
  }
  function findingsOf(item) {
    return item && item.findings || [];
  }
  function activeFindings(item) {
    return findingsOf(item).filter(function (finding) { return finding.review_status !== 'rejected'; });
  }
  function listContracts(runningOnly) {
    var query = listQuery.toLowerCase();
    return reviews.filter(function (item) {
      if (runningOnly && !(item.status === 'pending' || item.status === 'running' || item.status === 'failed')) return false;
      var hay = ((item.filename || '') + ' ' + (item.contract_type || '')).toLowerCase();
      return !query || hay.indexOf(query) !== -1;
    });
  }
  function contractState(item) {
    if (item.status === 'failed') return { label: '审核失败', cls: 'arch' };
    if (item.status !== 'done') return { label: '审核中', cls: 'doing' };
    if (reviewStats(item).pending > 0) return { label: '待复核', cls: 'todo' };
    return { label: '已完成', cls: 'ok' };
  }
  function filteredFindings() {
    return findingsOf(selected).filter(function (finding) {
      if (riskSeverity !== 'all' && finding.severity !== riskSeverity) return false;
      if (riskReview !== 'all' && finding.review_status !== riskReview) return false;
      return true;
    });
  }
  function setPane(name) {
    byId('contractWorkbench').setAttribute('data-pane', name);
    document.querySelectorAll('[data-pane]').forEach(function (button) {
      if (button.tagName === 'BUTTON') button.classList.toggle('active', button.getAttribute('data-pane') === name);
    });
  }
  function closeSidebar() {
    window.PlatformShell.closeMobile();
  }
  function renderStats() {
    var pending = 0;
    var high = 0;
    var medium = 0;
    var low = 0;
    var running = 0;
    reviews.forEach(function (item) {
      if (item.status === 'done') {
        var counts = (item.result || {}).counts || {};
        high += counts.high || 0;
        medium += counts.medium || 0;
        low += counts.low || 0;
        pending += reviewStats(item).pending || 0;
      } else {
        running += 1;
      }
    });
    byId('statPending').textContent = pending;
    byId('statHigh').textContent = high;
    byId('statMedium').textContent = medium;
    byId('statRunning').textContent = reviews.length;
    byId('sbTotal').textContent = '共 ' + reviews.length + ' 份合同';
    byId('cntCtRunning').textContent = running;
    byId('cntCtContracts').textContent = reviews.length;
  }
  function renderContractTable(runningOnly) {
    byId('ctTable').className = 'ct-table ' + (runningOnly ? 'mode-tasks' : 'mode-contracts');
    var items = listContracts(runningOnly);
    byId('ctHead').innerHTML = runningOnly
      ? '<tr><th>合同</th><th style="width:110px">状态</th><th style="width:150px">上传时间</th><th style="width:76px">操作</th></tr>'
      : '<tr><th>合同</th><th style="width:110px">状态</th><th style="width:110px">类型</th><th style="width:120px">风险</th><th style="width:140px">最近更新</th><th style="width:76px">操作</th></tr>';
    if (!items.length) {
      byId('ctRows').innerHTML = '<tr><td colspan="' + (runningOnly ? 4 : 6) + '" class="ct-empty">' +
        (runningOnly ? '暂无审核中的合同' : '暂无合同审核记录') + '</td></tr>';
      return;
    }
    byId('ctRows').innerHTML = items.map(function (item) {
      var result = item.result || {};
      var counts = result.counts || {};
      var state = contractState(item);
      var file = '<div class="ct-file"><span class="file-icon">' + esc(fileType(item.filename)) + '</span>' +
        '<div class="ct-file-copy"><b title="' + esc(item.filename) + '">' + esc(item.filename || '未命名合同') + '</b>' +
        '<small>' + esc(item.contract_type || '未分类') + ' · ' + esc(formatSize(item.size) || '—') + '</small></div></div>';
      var open = '<button type="button" class="ct-open" data-open="' + esc(item.id) + '">进入</button>';
      if (runningOnly) {
        return '<tr data-contract="' + esc(item.id) + '">' +
          '<td>' + file + '</td>' +
          '<td><span class="ct-st ' + state.cls + '">' + esc(state.label) + '</span></td>' +
          '<td><span class="ct-time">' + esc(formatDate(item.created_at)) + '</span></td>' +
          '<td>' + open + '</td></tr>';
      }
      var risk = item.status === 'done'
        ? '<span class="r-high">高 ' + (counts.high || 0) + '</span><span class="r-other">中 ' + (counts.medium || 0) + '</span>'
        : '<span class="r-muted">待生成</span>';
      return '<tr data-contract="' + esc(item.id) + '">' +
        '<td>' + file + '</td>' +
        '<td><span class="ct-st ' + state.cls + '">' + esc(state.label) + '</span></td>' +
        '<td>' + esc(item.contract_type || '未分类') + '</td>' +
        '<td><span class="ct-risk">' + risk + '</span></td>' +
        '<td><span class="ct-time">' + esc(formatDate(item.updated_at || item.created_at)) + '</span></td>' +
        '<td>' + open + '</td></tr>';
    }).join('');
  }
  function renderTable() {
    renderContractTable(taskFilter === 'running');
  }
  function sevLabel(severity) {
    return { high: '高风险', medium: '中风险', low: '低风险' }[severity] || '提示';
  }
  async function showProblems(id) {
    var item = reviews.find(function (x) { return x.id === id; });
    if (!item) return;
    problemContext = id;
    problemSeverity = 'all';
    setView('problems', true);
    byId('probContract').textContent = item.filename || '未命名合同';
    byId('probMeta').textContent = [item.contract_type || '未分类', modeLabel(item.mode),
      formatDate(item.updated_at || item.created_at)].join(' · ');
    byId('problemRows').innerHTML = '<tr><td colspan="5" class="ct-loading">加载中…</td></tr>';
    try {
      var data = await api('/api/contract-reviews/' + encodeURIComponent(id));
      if (problemContext !== id) return;
      problemFindings = findingsOf(data);
      selected = data;
    } catch (error) {
      problemFindings = findingsOf(item);
      toast(error.message);
    }
    renderProblems();
  }
  function renderProblems() {
    var item = reviews.find(function (x) { return x.id === problemContext; });
    if (!item) { backToList(); return; }
    var counts = { high: 0, medium: 0, low: 0 };
    problemFindings.forEach(function (finding) {
      if (counts[finding.severity] != null) counts[finding.severity] += 1;
    });
    var pending = reviewStats(item).pending;
    byId('probStats').innerHTML =
      '<span><b>' + problemFindings.length + '</b> 项问题</span>' +
      '<span>待复核 ' + pending + '</span>' +
      '<span class="ph-high">高风险 ' + counts.high + '</span>' +
      '<span class="ph-medium">中风险 ' + counts.medium + '</span>' +
      '<span>低风险 ' + counts.low + '</span>';
    byId('probCntAll').textContent = problemFindings.length;
    byId('probCntHigh').textContent = counts.high;
    byId('probCntMedium').textContent = counts.medium;
    byId('probCntLow').textContent = counts.low;
    var list = problemFindings.filter(function (finding) {
      return problemSeverity === 'all' || finding.severity === problemSeverity;
    });
    var rank = { high: 0, medium: 1, low: 2 };
    list.sort(function (a, b) {
      var ra = rank[a.severity] == null ? 3 : rank[a.severity];
      var rb = rank[b.severity] == null ? 3 : rank[b.severity];
      return ra - rb;
    });
    byId('problemRows').innerHTML = list.length
      ? list.map(function (finding) {
        return '<tr data-finding="' + esc(finding.id || '') + '">' +
          '<td><span class="ct-sev ' + esc(finding.severity || 'low') + '">' + sevLabel(finding.severity) + '</span></td>' +
          '<td><div class="ct-problem"><b>' + esc(finding.title || '') + '</b>' +
          '<small>' + esc(finding.category || '合同风险') + '</small></div></td>' +
          '<td><span class="ct-evidence">' + esc(finding.explanation || finding.evidence || '—') + '</span></td>' +
          '<td>' + (/^LLM-/.test(finding.rule_id || '')
            ? '<span class="mode-badge">模型</span>'
            : '<span class="ct-rule">' + esc(finding.rule_id || '—') + '</span>') + '</td>' +
          '<td><button type="button" class="ct-open" data-open>查看</button></td></tr>';
      }).join('')
      : '<tr><td colspan="5" class="ct-empty">' + (problemFindings.length ? '该程度下无问题' : '本份合同未发现风险') + '</td></tr>';
  }
  function emptyState(title, description, action) {
    return '<div class="state-panel"><div class="state-icon"><svg viewBox="0 0 24 24"><path d="M14 3H6v18h12V7l-4-4Z"/><path d="M14 3v4h4M9 12h6M9 16h6"/></svg></div>' +
      '<h2>' + esc(title) + '</h2><p>' + esc(description) + '</p>' + (action || '') + '</div>';
  }
  function riskEmptyState(title, description) {
    return '<div class="risk-shell"><div class="panel-head"><h2>风险提示</h2></div>' +
      '<div class="risk-empty"><div class="state-icon"><svg viewBox="0 0 24 24"><path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/><path d="m8.5 12 2.2 2.2 4.8-5"/></svg></div>' +
      '<h3>' + esc(title) + '</h3><p>' + esc(description) + '</p>' +
      '<div class="risk-empty-guide"><div><b>01</b><span>风险等级与分类</span></div><div><b>02</b><span>合同原文证据</span></div><div><b>03</b><span>人工复核结论</span></div></div></div></div>';
  }
  function renderPending(item) {
    var failed = item.status === 'failed';
    var steps = ['上传合同', '解析正文', '规则检查'];
    if (item.mode === 'hybrid') steps.push('模型复核');
    steps.push('人工复核');
    var current = failed ? -1 : (item.status === 'pending' ? 1 : 2);
    var meta = [item.filename || '未命名合同', item.contract_type || '未分类', modeLabel(item.mode),
      '上传于 ' + formatDate(item.created_at)].join(' · ');
    return '<div class="document-shell">' + emptyState(failed ? '合同审核失败' : '正在审核合同',
      failed ? (item.error || '审核过程中发生异常，可重新发起审核。') : '正在解析合同正文并执行规则检查，完成后自动展示风险提示。',
      '<div class="state-meta">' + esc(meta) + '</div>' +
      '<div class="state-steps">' + steps.map(function (step, index) {
        var cls = index < current ? 'done' : (index === current ? 'active' : '');
        return '<div class="state-step ' + cls + '"><i>' + (index < current ? '✓' : index + 1) + '</i><span>' + step + '</span></div>';
      }).join('') + '</div>' +
      '<div class="state-actions"><button type="button" class="btn" data-back-list>返回列表</button>' +
      (failed ? '<button class="btn primary" type="button" data-rerun>重新审核</button>' : '') + '</div>') + '</div>';
  }
  function findingRange(finding) {
    var anchors = {
      'CTR-AMOUNT-02': ['合同总金额', '合同总价'],
      'CTR-DATE-02': ['合同期限', '服务期限'],
      'CTR-PLACEHOLDER-01': ['待补', '待定', '___'],
      'CTR-DATA-01': ['患者', '个人信息', '病历'],
      'CTR-IP-01': ['软件', '系统', '技术成果'],
      'CTR-RISK-01': ['单方变更', '随时变更'],
      'CTR-RISK-02': ['自动续期', '续签'],
      'CTR-RISK-03': ['预付款'],
      'CTR-RISK-04': ['无限责任', '无条件承担']
    };
    var anchor = (anchors[finding.rule_id] || []).find(function (word) { return sourceText.indexOf(word) !== -1; });
    if (anchor) {
      var position = sourceText.indexOf(anchor);
      var lineStart = sourceText.lastIndexOf('\n', position) + 1;
      var lineEnd = sourceText.indexOf('\n', position);
      return { start: lineStart, end: lineEnd === -1 ? sourceText.length : lineEnd, finding: finding };
    }
    var evidence = String(finding.evidence || '').replace(/…/g, '').trim();
    if (evidence.length < 2) return null;
    var start = sourceText.indexOf(evidence);
    var end = start === -1 ? -1 : start + evidence.length;
    if (start === -1) {
      var candidates = evidence.split(/[；;\n]/).map(function (part) { return part.trim(); }).filter(function (part) { return part.length >= 4; });
      candidates.sort(function (a, b) { return b.length - a.length; });
      for (var i = 0; i < candidates.length; i += 1) {
        start = sourceText.indexOf(candidates[i]);
        if (start !== -1) { end = start + candidates[i].length; break; }
      }
    }
    return start === -1 ? null : { start: start, end: end, finding: finding };
  }
  function highlightedSource() {
    var findings = activeFindings(selected);
    var ranges = findings.map(findingRange).filter(Boolean).sort(function (a, b) {
      return (b.end - b.start) - (a.end - a.start);
    });
    var accepted = [];
    ranges.forEach(function (range) {
      var overlaps = accepted.some(function (other) { return range.start < other.end && range.end > other.start; });
      if (!overlaps) accepted.push(range);
    });
    accepted.sort(function (a, b) { return a.start - b.start; });
    var indexOf = {};
    findings.forEach(function (finding, index) { indexOf[finding.id] = index + 1; });
    var html = '';
    var cursor = 0;
    accepted.forEach(function (range) {
      html += esc(sourceText.slice(cursor, range.start));
      var finding = range.finding;
      html += '<mark class="hl" data-finding="' + esc(finding.id) + '" title="' + esc(finding.title) + '">' +
        '<span class="marker-index"><b>' + indexOf[finding.id] + '</b></span>' + esc(sourceText.slice(range.start, range.end)) + '</mark>';
      cursor = range.end;
    });
    return html + esc(sourceText.slice(cursor));
  }
  function renderChecklist() {
    var checks = (selected.result && selected.result.checklist) || [];
    if (!checks.length) return '<div class="empty">暂无可用的要素检查结果</div>';
    return '<div class="checklist">' + checks.map(function (check) {
      var cls = check.status === 'pass' ? 'ok' : (check.status === 'attention' ? 'warn' : 'bad');
      var label = check.status === 'pass' ? '已识别' : (check.status === 'attention' ? '需关注' : '需补充');
      return '<div class="check-item"><span title="' + esc(check.explanation) + '">' + esc(check.title) + '</span><span class="' + cls + '">' + label + '</span></div>';
    }).join('') + '</div>';
  }
  function renderHistory() {
    var versions = selected.versions || [];
    if (!versions.length) return '<div class="empty">暂无审核轨迹</div>';
    return '<div class="history-list">' + versions.slice().reverse().map(function (version) {
      return '<div class="history-item"><span class="history-dot"></span><div><b>版本 ' + esc(version.version) + ' · ' + esc(version.note || '审核记录') + '</b>' +
        '<p>' + esc(version.username || '系统') + ' · ' + esc(formatDate(version.created_at)) + '</p></div></div>';
    }).join('') + '</div>';
  }
  function renderDocument() {
    if (!selected) {
      byId('detailPanel').innerHTML = emptyState('选择一份合同开始审阅', '',
        '<button class="btn primary" data-new-review>新建合同审核</button>');
      return;
    }
    if (selected.status !== 'done') {
      byId('detailPanel').innerHTML = renderPending(selected);
      return;
    }
    var result = selected.result || {};
    var stats = reviewStats(selected);
    var mode = selected.mode === 'hybrid' ? 'hybrid' : 'rules';
    var modelInfo = result.model_review || {};
    var total = findingsOf(selected).length;
    var reviewed = stats.confirmed + stats.rejected;
    var percent = total ? Math.round(reviewed / total * 100) : 100;
    var tabs = [['source', '合同原文'], ['checklist', '要素检查'], ['history', '审核轨迹']];
    var modelNote = '';
    if (mode === 'hybrid' && modelInfo.status && modelInfo.status !== 'ok') {
      modelNote = '<div class="model-note">模型复核未完成（' + esc(modelInfo.error || modelInfo.status) + '），本次结果按仅规则出具。</div>';
    }
    byId('detailPanel').innerHTML = '<div class="document-shell"><div class="document-head">' +
      '<div class="document-title-row"><div class="document-title"><span class="file-icon">' + esc(fileType(selected.filename)) + '</span><div style="min-width:0">' +
      '<h2>' + esc(selected.filename || '未命名合同') + '</h2><div class="document-meta">' + esc(selected.contract_type || '未分类') + ' · ' + esc(formatSize(selected.size)) + ' · ' + esc(formatDate(selected.created_at)) + '</div></div></div>' +
      '<div class="document-actions"><select id="rerunMode" aria-label="重新审核方式"><option value="rules"' + (mode === 'rules' ? ' selected' : '') + '>仅规则</option><option value="hybrid"' + (mode === 'hybrid' ? ' selected' : '') + '>规则+模型</option></select><a class="btn" href="/api/contract-reviews/' + encodeURIComponent(selected.id) + '/export">导出</a><button class="btn" type="button" data-rerun ' + (selected.status === 'running' ? 'disabled' : '') + '>重新审核</button><button class="btn danger" type="button" data-delete>删除</button></div></div>' +
      '<div class="document-badges">' + statusBadge(selected.status) + riskBadge(result.risk_level) + '<span class="mode-badge">' + modeLabel(mode) + '</span>' +
      (modelInfo.status === 'ok' && modelInfo.accepted ? '<span class="mode-badge">模型补充 ' + modelInfo.accepted + ' 项</span>' : '') +
      '<span class="badge neutral">当前版本 ' + esc(result.version || 1) + '</span></div></div>' +
      modelNote +
      '<div class="summary">' + esc(result.summary || '审核已完成，请结合合同原件与交易背景核对提示。') + '</div>' +
      '<div class="review-progress" style="margin:8px 16px 0"><span>人工复核 ' + reviewed + '/' + total + '</span><span class="progress-track"><i style="width:' + percent + '%"></i></span><span>' + percent + '%</span></div>' +
      '<div class="tabs" style="padding:0 16px">' + tabs.map(function (tab) {
        return '<button type="button" data-tab="' + tab[0] + '" class="' + (activeTab === tab[0] ? 'active' : '') + '">' + tab[1] + '</button>';
      }).join('') + '</div>' +
      '<div class="document-body">' + (activeTab === 'source' ?
        '<div class="source-wrap"><article class="paper"><div class="paper-head"><b>合同正文</b></div><div class="source-text" id="sourceText">' + highlightedSource() + '</div></article></div>' :
        '<div class="tab-content">' + (activeTab === 'checklist' ? renderChecklist() : renderHistory()) + '</div>') + '</div></div>';
  }
  function renderRiskPanel() {
    if (!selected) {
      byId('riskPanel').innerHTML = riskEmptyState('尚未选择合同', '');
      return;
    }
    if (selected.status !== 'done') {
      byId('riskPanel').innerHTML = riskEmptyState(selected.status === 'failed' ? '暂未生成风险提示' : '风险提示生成中',
        selected.status === 'failed' ? '合同审核失败，请重新发起审核。' : '审核完成后展示风险证据。');
      return;
    }
    var findings = filteredFindings();
    if (!findings.some(function (finding) { return finding.id === activeFindingId; })) activeFindingId = findings.length ? findings[0].id : '';
    var active = findings.find(function (finding) { return finding.id === activeFindingId; });
    var list = findings.length ? findings.map(function (finding, index) {
      return '<button type="button" class="risk-card ' + esc(finding.severity) + (finding.id === activeFindingId ? ' active' : '') + '" data-risk="' + esc(finding.id) + '">' +
        '<div class="risk-card-top"><h3>' + esc(finding.title) + '</h3>' + severityBadge(finding.severity) + '</div>' +
        '<div class="risk-card-meta"><span>#' + (index + 1) + '</span><span>' + esc(finding.category || '合同风险') + '</span>' +
        (finding.review_status !== 'pending' ? '<span>已复核</span>' : '') + '</div>' +
        (finding.evidence ? '<div class="risk-evidence">' + esc(finding.evidence) + '</div>' : '') + '</button>';
    }).join('') : '<div class="empty">当前筛选条件下暂无风险提示</div>';
    var detail = '';
    if (active) {
      var reviewed = active.review_status !== 'pending';
      var reviewedLabels = { confirmed: '确认保留', rejected: '标记误报', pending: '待复核' };
      detail = '<div class="risk-detail"><div class="risk-detail-head"><div><div class="small muted">风险详情</div><h3>' + esc(active.title) + '</h3></div>' + severityBadge(active.severity) + '</div>' +
        '<div class="detail-grid"><div class="detail-field"><span>条款位置</span><b>' + esc(active.category || '合同正文') + '</b></div><div class="detail-field"><span>规则编号</span><b>' + esc(active.rule_id || '—') + '</b></div></div>' +
        '<div class="detail-section"><h4>原文证据</h4><div class="evidence">' + esc(active.evidence || '规则未提供可摘录的原文证据') + '</div><button type="button" class="btn sm" style="margin-top:6px" data-locate="' + esc(active.id) + '">定位原文</button></div>' +
        '<div class="detail-section"><h4>风险解释</h4><p>' + esc(active.explanation) + '</p></div>' +
        '<div class="detail-section"><h4>处理建议</h4><p>' + esc(active.suggestion || '请结合交易背景并由法务复核。') + '</p></div>' +
        '<div class="detail-section"><h4>人工复核</h4>' + (reviewed ?
          '<div class="reviewed">复核结论：' + esc(reviewedLabels[active.review_status]) + '<br>复核人：' + esc(active.reviewer || '—') + '<br>时间：' + esc(formatDate(active.reviewed_at)) +
          (active.review_note ? '<br>备注：' + esc(active.review_note) : '') + '</div><div class="finding-actions"><button class="btn sm" type="button" data-reset="' + esc(active.id) + '">恢复待复核</button></div>' :
          '<textarea class="review-note" id="findingNote" maxlength="500" placeholder="填写复核说明（选填，将保存到审核轨迹）"></textarea><div class="finding-actions"><button class="btn sm primary" type="button" data-confirm="' + esc(active.id) + '">确认保留</button><button class="btn sm" type="button" data-reject="' + esc(active.id) + '">标记误报</button></div>') +
        '</div></div>';
    } else {
      detail = '<div class="risk-detail"><div class="empty">选择风险项</div></div>';
    }
    byId('riskPanel').innerHTML = '<div class="risk-shell"><div class="panel-head"><h2>风险提示</h2><span class="count-pill">' + findings.length + '</span></div>' +
      '<div class="risk-filters"><select id="riskSeverity" aria-label="风险等级筛选"><option value="all">全部等级</option><option value="high"' + (riskSeverity === 'high' ? ' selected' : '') + '>高风险</option><option value="medium"' + (riskSeverity === 'medium' ? ' selected' : '') + '>中风险</option><option value="low"' + (riskSeverity === 'low' ? ' selected' : '') + '>低风险</option></select>' +
      '<select id="riskReview" aria-label="复核状态筛选"><option value="all">全部状态</option><option value="pending"' + (riskReview === 'pending' ? ' selected' : '') + '>待复核</option><option value="confirmed"' + (riskReview === 'confirmed' ? ' selected' : '') + '>已确认</option><option value="rejected"' + (riskReview === 'rejected' ? ' selected' : '') + '>已标记误报</option></select></div>' +
      '<div class="risk-list">' + list + '</div>' + detail + '</div>';
  }
  function renderAll() {
    renderTable();
    renderDocument();
    renderRiskPanel();
    renderStats();
  }
  function syncSelectedSummary() {
    if (!selected) return;
    var summary = reviews.find(function (item) { return item.id === selected.id; });
    if (!summary) return;
    Object.keys(summary).forEach(function (key) { selected[key] = summary[key]; });
  }
  async function loadDetail(id, quiet) {
    var version = ++selectionVersion;
    if (detailController) detailController.abort();
    detailController = new AbortController();
    var options = { signal: detailController.signal };
    var data = await api('/api/contract-reviews/' + encodeURIComponent(id), options);
    if (version !== selectionVersion) return;
    selected = data;
    riskSeverity = 'all';
    riskReview = 'all';
    activeTab = 'source';
    if (data.status === 'done') {
      var source = await api('/api/contract-reviews/' + encodeURIComponent(id) + '/source', options);
      if (version !== selectionVersion) return;
      sourceText = source.text || '';
    } else {
      sourceText = '';
    }
    activeFindingId = '';
    if (pendingFindingId) {
      var hit = findingsOf(data).find(function (finding) { return finding.id === pendingFindingId; });
      if (hit) activeFindingId = hit.id;
      pendingFindingId = '';
    }
    var focusTarget = activeFindingId;
    syncSelectedSummary();
    renderAll();
    var activeCard = byId('riskPanel').querySelector('.risk-card.active');
    if (activeCard) activeCard.scrollIntoView({ block: 'nearest' });
    if (focusTarget) {
      requestAnimationFrame(function () { scrollToMark(focusTarget, true); });
    }
    if (!quiet && window.innerWidth <= 820) setPane(activeFindingId ? 'risks' : 'document');
    schedulePoll();
  }
  async function loadList(keep, focusId) {
    var version = ++selectionVersion;
    if (detailController) detailController.abort();
    var data = await api('/api/contract-reviews');
    if (version !== selectionVersion) return;
    reviews = data.reviews || [];
    var selectedStillExists = selected && reviews.some(function (item) { return item.id === selected.id; });
    if (focusId) {
      var target = reviews.find(function (item) { return item.id === focusId; });
      if (target) {
        selected = target;
        await loadDetail(target.id, true);
      } else if (!selectedStillExists) {
        selected = null;
        sourceText = '';
      }
    } else if (!selectedStillExists) {
      selected = null;
      sourceText = '';
    } else {
      syncSelectedSummary();
    }
    renderAll();
    schedulePoll();
  }
  function setView(name, sync) {
    view = name;
    byId('viewList').hidden = name !== 'list';
    byId('viewProblems').hidden = name !== 'problems';
    byId('viewDetail').hidden = name !== 'detail';
    byId('viewRules').hidden = name !== 'rules';
    byId('backListBtn').hidden = name === 'list';
    byId('backListBtn').textContent = (name === 'detail' && problemContext) ? '返回问题清单' : '返回列表';
    byId('rulesBtn').hidden = name === 'rules';
    byId('newReviewBtn').hidden = name === 'rules';
    byId('wsTitle').textContent = name === 'rules' ? '合同规则制定'
      : (name === 'detail' ? '合同审核详情' : (name === 'problems' ? '合同问题清单' : '合同审核'));
    if (name === 'rules') mountRules();
    if (sync) {
      var url = name === 'rules' ? '/contracts?view=rules'
        : (name === 'detail' && selected ? '/contracts?review=' + encodeURIComponent(selected.id) : '/contracts');
      if (name === 'problems' && problemContext) url = '/contracts?review=' + encodeURIComponent(problemContext) + '&view=problems';
      history.replaceState(null, '', url);
    }
  }
  function mountRules() {
    if (ruleAuthoring) { ruleAuthoring.refresh(); return; }
    if (!window.RuleAuthoring) return;
    ruleAuthoring = window.RuleAuthoring.mount({
      host: 'contractRulesHost', domain: 'contract_review', toast: toast
    });
  }
  async function openDetail(id, sync, findingId) {
    var target = reviews.find(function (item) { return item.id === id; });
    if (!target) return;
    selected = target;
    activeFindingId = '';
    pendingFindingId = findingId || '';
    setView('detail', false);
    if (sync) history.replaceState(null, '', '/contracts?review=' + encodeURIComponent(id));
    try { await loadDetail(id); }
    catch (error) { if (error.name !== 'AbortError') toast(error.message); }
    schedulePoll();
  }
  function backToList() {
    clearTimeout(pollTimer);
    if (detailController) detailController.abort();
    selected = null;
    sourceText = '';
    problemContext = '';
    problemFindings = [];
    pendingFindingId = '';
    activeFindingId = '';
    setView('list', true);
    renderAll();
    schedulePoll();
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    var inFlight = function (item) { return item.status === 'pending' || item.status === 'running'; };
    var activeId = selected && inFlight(selected) ? selected.id : null;
    var anyRunning = reviews.some(inFlight);
    if (!activeId && !anyRunning) return;
    pollTimer = setTimeout(async function () {
      try {
        if (activeId) {
          var data = await api('/api/contract-reviews/' + encodeURIComponent(activeId));
          if (!selected || selected.id !== activeId) return;
          if (data.status === 'done' || data.status === 'failed') {
            await loadList(true, activeId);
            toast(data.status === 'done' ? '合同审核已完成' : '合同审核失败，请查看原因后重试');
          } else {
            selected = data;
            renderAll();
            schedulePoll();
          }
        } else {
          await loadList(true);
          schedulePoll();
        }
      } catch (error) {
        toast(error.message);
        schedulePoll();
      }
    }, 1500);
  }
  function scrollToMark(id, flash) {
    var marker = byId('detailPanel').querySelector('mark[data-finding="' + CSS.escape(id) + '"]');
    if (!marker) return false;
    marker.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (flash) {
      marker.classList.remove('flash');
      void marker.offsetWidth;
      marker.classList.add('flash');
      setTimeout(function () { marker.classList.remove('flash'); }, 1800);
    }
    return true;
  }
  function locateFinding(id) {
    var finding = findingsOf(selected).find(function (item) { return item.id === id; });
    if (!finding) return;
    activeFindingId = id;
    activeTab = 'source';
    setPane('document');
    renderDocument();
    renderRiskPanel();
    if (!scrollToMark(id, true)) {
      toast('该证据为规则归纳内容或包含多处摘录，未能在原文中精确匹配，请查看右侧证据。');
      if (window.innerWidth <= 820) setPane('risks');
    }
  }
  async function reviewFinding(id, status) {
    if (!selected || reviewBusy) return;
    var rid = selected.id;
    var noteBox = byId('findingNote');
    var note = noteBox ? noteBox.value.trim() : '';
    reviewBusy = true;
    byId('riskPanel').querySelectorAll('button').forEach(function (button) { button.disabled = true; });
    try {
      await api('/api/contract-reviews/' + encodeURIComponent(rid) + '/findings/' + encodeURIComponent(id) + '/review', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: status, note: note })
      });
      await loadDetail(rid, true);
      await loadList(true, rid);
      toast(status === 'rejected' ? '已标记误报，并生成新的审核版本' : status === 'confirmed' ? '已确认保留，并生成新的审核版本' : '已恢复为待复核');
    } catch (error) {
      toast(error.message);
    } finally {
      reviewBusy = false;
      byId('riskPanel').querySelectorAll('button').forEach(function (button) { button.disabled = false; });
    }
  }
  var modelReady = null;
  function selectedMode() {
    var input = document.querySelector('input[name="reviewMode"]:checked');
    return input ? input.value : 'rules';
  }
  function updateModeHint() {
    var hint = byId('modeHint');
    var flow = byId('uploadFlow');
    if (!hint || !flow) return;
    var hybrid = selectedMode() === 'hybrid';
    var missing = hybrid && modelReady === false;
    hint.className = 'mode-hint' + (missing ? ' warn' : '');
    hint.textContent = missing
      ? '当前未配置模型 Key，选择“规则+模型”也会自动按仅规则完成；模型接入由部署人员配置。'
      : '规则+模型需要已配置模型 Key；未配置时自动按仅规则完成。';
    flow.textContent = hybrid
      ? '上传合同 → 解析正文 → 规则检查 → 模型复核 → 人工复核'
      : '上传合同 → 解析正文 → 规则检查 → 人工复核';
  }
  async function refreshModelHint() {
    try {
      var settings = await fetch('/api/settings').then(function (response) { return response.json(); });
      modelReady = !!settings.has_key;
    } catch (error) {
      modelReady = null;
    }
    updateModeHint();
  }
  function openUpload() {
    byId('uploadError').textContent = '';
    byId('uploadMask').hidden = false;
    document.body.style.overflow = 'hidden';
    updateModeHint();
    refreshModelHint();
    setTimeout(function () { byId('fileInput').focus(); }, 0);
  }
  function closeUpload() {
    byId('uploadMask').hidden = true;
    document.body.style.overflow = '';
  }
  function setFile(file) {
    byId('uploadError').textContent = '';
    if (!file) return;
    var valid = allowedExtensions.some(function (extension) { return file.name.toLowerCase().endsWith(extension); });
    if (!valid) { byId('uploadError').textContent = '仅支持 PDF、DOCX、TXT 和 MD 文件'; return; }
    if (file.size > 20 * 1024 * 1024) { byId('uploadError').textContent = '文件超过 20MB 限制'; return; }
    if (!file.size) { byId('uploadError').textContent = '文件内容为空'; return; }
    var transfer = new DataTransfer();
    transfer.items.add(file);
    byId('fileInput').files = transfer.files;
    byId('fileName').textContent = file.name + ' · ' + formatSize(file.size);
    if (!byId('titleInput').value) byId('titleInput').value = file.name.replace(/\.[^.]+$/, '');
  }
  function resetUpload() {
    byId('uploadForm').reset();
    byId('fileName').textContent = '点击选择或拖入合同文件';
    byId('uploadError').textContent = '';
    updateModeHint();
  }
  function bindEvents() {
    document.querySelectorAll('[data-lfilter]').forEach(function (button) {
      button.addEventListener('click', function () {
        taskFilter = button.getAttribute('data-lfilter');
        document.querySelectorAll('[data-lfilter]').forEach(function (item) { item.classList.toggle('on', item === button); });
        renderTable();
      });
    });
    byId('listSearch').addEventListener('input', function () { listQuery = this.value.trim(); renderTable(); });
    byId('ctRows').addEventListener('click', function (event) {
      var row = event.target.closest('[data-contract]');
      if (!row) return;
      var review = reviews.find(function (item) { return item.id === row.getAttribute('data-contract'); });
      if (review && review.status === 'done') showProblems(review.id);
      else openDetail(row.getAttribute('data-contract'), true);
    });
    document.querySelectorAll('[data-psev]').forEach(function (chip) {
      chip.addEventListener('click', function () {
        problemSeverity = chip.getAttribute('data-psev');
        document.querySelectorAll('[data-psev]').forEach(function (item) { item.classList.toggle('on', item === chip); });
        renderProblems();
      });
    });
    byId('problemRows').addEventListener('click', function (event) {
      var row = event.target.closest('tr[data-finding]');
      if (!row || !problemContext) return;
      openDetail(problemContext, true, row.getAttribute('data-finding'));
    });
    byId('rulesBtn').addEventListener('click', function () { setView('rules', true); });
    byId('backListBtn').addEventListener('click', function () {
      if (view === 'detail' && problemContext) showProblems(problemContext);
      else backToList();
    });
    document.querySelectorAll('[data-pane]').forEach(function (button) {
      button.addEventListener('click', function () { setPane(button.getAttribute('data-pane')); });
    });
    byId('detailPanel').addEventListener('click', async function (event) {
      var marker = event.target.closest('mark[data-finding]');
      if (marker) { setPane('risks'); activeFindingId = marker.getAttribute('data-finding'); renderRiskPanel(); return; }
      var tab = event.target.closest('[data-tab]');
      if (tab) { activeTab = tab.getAttribute('data-tab'); renderDocument(); return; }
      if (event.target.closest('[data-new-review]')) { openUpload(); return; }
      if (event.target.closest('[data-back-list]')) { backToList(); return; }
      var rerun = event.target.closest('[data-rerun]');
      if (rerun && selected) {
        rerun.disabled = true;
        var modeSelect = byId('rerunMode');
        var rerunMode = modeSelect ? modeSelect.value : (selected.mode === 'hybrid' ? 'hybrid' : 'rules');
        try {
          await api('/api/contract-reviews/' + encodeURIComponent(selected.id) + '/run', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({mode: rerunMode})
          });
          selected.mode = rerunMode;
          await loadList(true, selected.id);
          toast('已按“' + modeLabel(rerunMode) + '”重新发起合同审核');
        } catch (error) { toast(error.message); rerun.disabled = false; }
        return;
      }
      var remove = event.target.closest('[data-delete]');
      if (remove && selected && confirm('确定删除该合同审核记录及本地原文？此操作不可撤销。')) {
        remove.disabled = true;
        try {
          await api('/api/contract-reviews/' + encodeURIComponent(selected.id), { method: 'DELETE' });
          await loadList(true);
          backToList();
          toast('合同审核记录已删除');
        } catch (error) { toast(error.message); remove.disabled = false; }
      }
    });
    byId('riskPanel').addEventListener('change', function (event) {
      if (event.target.id === 'riskSeverity') { riskSeverity = event.target.value; activeFindingId = ''; renderRiskPanel(); }
      if (event.target.id === 'riskReview') { riskReview = event.target.value; activeFindingId = ''; renderRiskPanel(); }
    });
    byId('riskPanel').addEventListener('click', function (event) {
      var risk = event.target.closest('[data-risk]');
      if (risk) {
        activeFindingId = risk.getAttribute('data-risk');
        renderRiskPanel();
        if (byId('contractWorkbench').getAttribute('data-pane') === 'document') {
          renderDocument();
          scrollToMark(activeFindingId, true);
        }
        return;
      }
      var locate = event.target.closest('[data-locate]');
      if (locate) { locateFinding(locate.getAttribute('data-locate')); return; }
      var confirmButton = event.target.closest('[data-confirm]');
      if (confirmButton) { reviewFinding(confirmButton.getAttribute('data-confirm'), 'confirmed'); return; }
      var rejectButton = event.target.closest('[data-reject]');
      if (rejectButton) { reviewFinding(rejectButton.getAttribute('data-reject'), 'rejected'); return; }
      var reset = event.target.closest('[data-reset]');
      if (reset) reviewFinding(reset.getAttribute('data-reset'), 'pending');
    });
    byId('newReviewBtn').addEventListener('click', openUpload);
    byId('closeUploadBtn').addEventListener('click', closeUpload);
    byId('cancelUploadBtn').addEventListener('click', closeUpload);
    byId('uploadMask').addEventListener('click', function (event) { if (event.target === byId('uploadMask')) closeUpload(); });
    byId('fileInput').addEventListener('change', function () { setFile(byId('fileInput').files[0]); });
    document.querySelectorAll('input[name="reviewMode"]').forEach(function (input) {
      input.addEventListener('change', updateModeHint);
    });
    ['dragenter', 'dragover'].forEach(function (name) {
      byId('dropzone').addEventListener(name, function (event) { event.preventDefault(); byId('dropzone').classList.add('dragover'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
      byId('dropzone').addEventListener(name, function (event) { event.preventDefault(); byId('dropzone').classList.remove('dragover'); });
    });
    byId('dropzone').addEventListener('drop', function (event) { setFile(event.dataTransfer.files[0]); });
    byId('uploadForm').addEventListener('submit', async function (event) {
      event.preventDefault();
      byId('uploadError').textContent = '';
      var file = byId('fileInput').files[0];
      if (!file) { byId('uploadError').textContent = '请先选择合同文件'; return; }
      if (file.size > 20 * 1024 * 1024) { byId('uploadError').textContent = '文件超过 20MB 限制'; return; }
      var form = new FormData();
      form.append('file', file);
      form.append('title', byId('titleInput').value.trim());
      form.append('contract_type', byId('typeInput').value);
      form.append('mode', selectedMode());
      byId('uploadBtn').disabled = true;
      byId('uploadBtn').textContent = '上传并审核中…';
      try {
        var data = await api('/api/contract-reviews', { method: 'POST', body: form });
        closeUpload();
        resetUpload();
        selected = data.review;
        setView('detail', false);
        history.replaceState(null, '', '/contracts?review=' + encodeURIComponent(data.review.id));
        await loadList(true, data.review.id);
        setPane('document');
        toast(data.duplicate ? '该合同已存在，已打开原审核记录' : '合同已上传，正在解析正文并审核');
      } catch (error) {
        byId('uploadError').textContent = error.message;
      } finally {
        byId('uploadBtn').disabled = false;
        byId('uploadBtn').textContent = '上传并开始审核';
      }
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        if (!byId('uploadMask').hidden) closeUpload();
        closeSidebar();
      }
    });
  }
  bindEvents();
  (async function () {
    await window.PlatformShell.init({
      activeModule: 'contract-review',
      cases: true,
      navigate: function (button) {
        if (button.getAttribute('data-module') === 'contract-review') return;
        var path = button.getAttribute('data-path');
        if (path) { location.href = path; return; }
        location.href = '/workbench?view=' + encodeURIComponent(button.getAttribute('data-nav') || 'overview');
      }
    });
    var params = new URLSearchParams(location.search);
    try {
      await loadList();
    } catch (error) {
      byId('ctRows').innerHTML = '<tr><td colspan="6" class="ct-empty">加载失败：' + esc(error.message) + '</td></tr>';
      byId('detailPanel').innerHTML = emptyState('工作台加载失败', error.message, '<button class="btn" type="button" onclick="location.reload()">重新加载</button>');
      toast(error.message);
    }
    if (params.get('view') === 'rules') {
      setView('rules', false);
    } else if (params.get('review')) {
      var deepId = params.get('review');
      if (reviews.some(function (item) { return item.id === deepId; })) {
        if (params.get('view') === 'problems') await showProblems(deepId);
        else await openDetail(deepId, false);
      } else {
        setView('list', false);
      }
    } else {
      setView('list', false);
    }
    if (params.get('action') === 'new') {
      history.replaceState(null, '', '/contracts');
      openUpload();
    }
  })();
})();
