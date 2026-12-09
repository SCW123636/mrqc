/* 规则制定：规则目录 / 规则草稿 / 复核候选 / 规则文档 / 变更记录与回滚。
   病历质控与合同审核共用同一套界面，仅 domain 与目录来源不同。 */
(function () {
  'use strict';

  var RECORD = 'record_qc';
  var CONTRACT = 'contract_review';
  var ORIGIN_LABELS = {rule: '形式规则', llm: '内涵判断', insurance: '医保提示',
                       builtin: '内置检查项', custom: '自定义规则'};
  var SEVERITY_LABELS = {high: '高风险', medium: '中风险', low: '低风险'};
  var DRAFT_LABELS = {draft: '草稿', approved: '已生效', rejected: '已驳回'};
  var AUDIT_LABELS = {
    rule_draft_create: '新建草稿', rule_draft_update: '修改草稿', rule_draft_delete: '删除草稿',
    rule_draft_approve: '确认生效', rule_draft_reject: '驳回草稿', rule_set_restore: '回滚规则集',
    rule_candidate_decision: '候选决策', knowledge_create: '新增文档', knowledge_status: '文档状态'
  };

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (char) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char];
    });
  }
  function today() {
    var d = new Date();
    var pad = function (n) { return String(n).padStart(2, '0'); };
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  }
  function fmtTime(value) {
    return value ? String(value).replace('T', ' ').slice(0, 16) : '—';
  }
  async function api(url, options) {
    var response = await fetch(url, options || {});
    var body = {};
    try { body = await response.json(); } catch (error) { body = {}; }
    if (!response.ok) {
      var detail = body.detail;
      if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg; }).join('；');
      throw new Error(detail || ('请求失败（' + response.status + '）'));
    }
    return body;
  }
  function jsonPost(url, payload, method) {
    return api(url, {method: method || 'POST', headers: {'Content-Type': 'application/json'},
                     body: JSON.stringify(payload || {})});
  }

  function mount(options) {
    options = options || {};
    var host = typeof options.host === 'string' ? document.getElementById(options.host) : options.host;
    if (!host) return null;
    var domain = options.domain === CONTRACT ? CONTRACT : RECORD;
    var isRecord = domain === RECORD;
    var toast = options.toast || function (message) { if (window.toast) window.toast(message); };
    var st = {
      tab: options.tab || 'catalog',
      catalog: [], sections: [], insurance: null, version: '',
      drafts: [], counts: {}, backups: [],
      candidates: [], candidateCounts: {},
      docs: [], audit: [], auditDenied: false,
      query: '', origin: 'all',
      isAdmin: false, user: null,
      form: null, docForm: false, busy: false, loaded: false
    };

    /* ---------- 数据 ---------- */
    async function loadCatalog() {
      if (isRecord) {
        var data = await api('/api/rules');
        st.sections = data.sections || [];
        st.insurance = data.insurance || null;
        st.version = data.rule_set_version || '';
        st.catalog = (data.rules || []).map(function (rule) {
          return {
            id: rule.id, title: rule.title, group: rule.section || '', dimension: rule.dimension || '',
            deduction: rule.deduction, veto: !!rule.veto, origin: rule.origin, source: rule.source || '',
            enabled: rule.enabled !== false, evidence_kind: rule.evidence_kind || 'hard',
            grade_clause: rule.grade_clause || '', ruleVersion: rule.version || '',
            sectionKey: sectionKeyOf(rule.section), editable: true, raw: rule
          };
        });
      } else {
        var rules = await api('/api/contract-rules');
        st.catalog = (rules.rules || []).map(function (rule) {
          return {
            id: rule.id, title: rule.title, group: rule.category || '', dimension: rule.severity || 'medium',
            deduction: 0, veto: false, origin: rule.origin || 'builtin', source: rule.source || '',
            enabled: true, pattern: rule.pattern || '', explanation: rule.explanation || '',
            suggestion: rule.suggestion || '', required: !!rule.required, editable: rule.origin === 'custom',
            raw: rule
          };
        });
      }
    }
    function sectionKeyOf(sectionName) {
      var hit = st.sections.filter(function (item) { return item.name === sectionName; })[0];
      return hit ? hit.key : '';
    }
    async function loadDrafts() {
      var data = await api('/api/rule-drafts?domain=' + encodeURIComponent(domain));
      st.drafts = data.drafts || [];
      st.counts = (data.counts || {})[domain] || {};
      st.backups = data.backups || [];
      if (data.rule_set_version) st.version = data.rule_set_version;
    }
    async function loadCandidates() {
      var data = await api('/api/rule-candidates?limit=50');
      st.candidates = data.candidates || [];
      st.candidateCounts = data.counts || {};
    }
    async function loadDocs() {
      var data = await api('/api/knowledge-base/documents?limit=100');
      st.docs = (data.documents || []).filter(function (doc) {
        return doc.domain === domain || doc.domain === 'shared';
      });
    }
    async function loadAudit() {
      try {
        var data = await api('/api/audit?limit=200');
        st.audit = (data.logs || []).filter(function (log) { return AUDIT_LABELS[log.action]; });
        st.auditDenied = false;
      } catch (error) {
        st.audit = [];
        st.auditDenied = true;
      }
    }
    async function loadUser() {
      try {
        var data = await api('/api/auth/me');
        st.user = data.user || null;
        st.isAdmin = !!st.user && st.user.role === 'admin';
      } catch (error) { st.isAdmin = false; }
    }
    async function refresh() {
      var jobs = [loadCatalog(), loadDrafts(), loadDocs(), loadAudit()];
      if (isRecord) jobs.push(loadCandidates());
      var results = await Promise.allSettled(jobs);
      var failed = results.filter(function (item) { return item.status === 'rejected'; });
      st.loaded = true;
      render();
      if (failed.length) toast('部分数据加载失败：' + failed[0].reason.message);
    }

    /* ---------- 渲染 ---------- */
    function tabs() {
      var pending = st.counts.draft || 0;
      var items = [['catalog', '规则目录', st.catalog.length], ['drafts', '规则草稿', pending]];
      if (isRecord) items.push(['candidates', '复核候选', st.candidateCounts.pending ? st.candidateCounts.pending.candidates : 0]);
      items.push(['docs', '规则文档', st.docs.length], ['audit', '变更记录与回滚', st.audit.length]);
      return '<div class="ra-tabs">' + items.map(function (item) {
        return '<button type="button" data-ra-tab="' + item[0] + '"' + (st.tab === item[0] ? ' class="on"' : '') + '>' +
          esc(item[1]) + ' <span>' + item[2] + '</span></button>';
      }).join('') + '<span class="spacer"></span>' +
        '<button type="button" class="primary" data-ra-act="new">新建规则草稿</button></div>';
    }
    function head() {
      return '';
    }
    function render() {
      host.innerHTML = '<div class="ra">' + head() + tabs() +
        '<div class="ra-body" id="raBody"></div></div>' + dialogShell();
      renderBody();
    }
    function renderBody() {
      var box = host.querySelector('#raBody');
      if (!box) return;
      if (!st.loaded) { box.innerHTML = '<div class="ra-empty">正在加载规则制定数据…</div>'; return; }
      if (st.tab === 'catalog') box.innerHTML = catalogHtml();
      else if (st.tab === 'drafts') box.innerHTML = draftsHtml();
      else if (st.tab === 'candidates') box.innerHTML = candidatesHtml();
      else if (st.tab === 'docs') box.innerHTML = docsHtml();
      else box.innerHTML = auditHtml();
    }

    function catalogRows() {
      var query = st.query.trim().toLowerCase();
      return st.catalog.filter(function (row) {
        if (st.origin !== 'all' && row.origin !== st.origin) return false;
        if (query && (row.id + ' ' + row.title + ' ' + row.group).toLowerCase().indexOf(query) < 0) return false;
        return true;
      });
    }
    function catalogHtml() {
      var origins = isRecord
        ? [['all', '全部'], ['rule', '形式规则'], ['llm', '内涵判断'], ['insurance', '医保提示']]
        : [['all', '全部'], ['builtin', '内置检查项'], ['custom', '自定义规则']];
      var rows = catalogRows();
      var head = isRecord
        ? '<tr><th>规则编号</th><th>质控点</th><th>维度</th><th>扣分</th><th>类型</th><th>依据</th><th>操作</th></tr>'
        : '<tr><th>规则编号</th><th>规则名称</th><th>分类</th><th>风险等级</th><th>判定线索</th><th>依据</th><th>操作</th></tr>';
      var body = rows.length ? rows.map(function (row) {
        var action = row.editable
          ? '<button type="button" class="sm" data-ra-act="revise" data-id="' + esc(row.id) + '">修订</button>'
          : '<span class="ra-muted">内置</span>';
        if (isRecord) {
          return '<tr><td class="num">' + esc(row.id) + '</td><td title="' + esc(row.title) + '">' + esc(row.title) + '</td>' +
            '<td>' + esc(row.dimension || '—') + '</td>' +
            '<td class="num">' + (row.veto ? '单项否决' : (Number(row.deduction) ? '-' + row.deduction : '0')) + '</td>' +
            '<td>' + esc(ORIGIN_LABELS[row.origin] || row.origin) + '</td>' +
            '<td class="ra-basis" title="' + esc(row.source) + '">' + esc(row.source || '—') + '</td><td>' + action + '</td></tr>';
        }
        return '<tr><td class="num">' + esc(row.id) + '</td><td title="' + esc(row.title) + '">' + esc(row.title) + '</td>' +
          '<td>' + esc(row.group || '—') + '</td><td>' + esc(SEVERITY_LABELS[row.dimension] || row.dimension) + '</td>' +
          '<td class="ra-basis" title="' + esc(row.pattern) + '">' + esc(row.pattern || '代码内置判定') + '</td>' +
          '<td class="ra-basis" title="' + esc(row.source) + '">' + esc(row.source || '—') + '</td><td>' + action + '</td></tr>';
      }).join('') : '<tr><td colspan="7" class="ra-empty">没有匹配的规则</td></tr>';
      return '<div class="ra-toolbar">' + origins.map(function (item) {
        return '<button type="button" class="chip' + (st.origin === item[0] ? ' on' : '') + '" data-ra-origin="' + item[0] + '">' + esc(item[1]) + '</button>';
      }).join('') + '<span class="sep"></span>' +
        '<input class="search" id="raQuery" placeholder="规则编号 / 名称" value="' + esc(st.query) + '">' +
        '<span class="spacer"></span><span class="ra-muted">共 ' + rows.length + ' 条</span></div>' +
        '<div class="ra-table-wrap"><table class="grid ra-table"><thead>' + head + '</thead><tbody id="raCatalogRows">' + body + '</tbody></table></div>' +
        '<div class="ra-foot">' + (isRecord
          ? '形式规则按条文确定性判定并计分；内涵判断由模型给出结论、须人工确认；医保规则只做支付合规提示，不扣病历质量分。'
          : '内置检查项由代码实现，不可在此修订；自定义规则按「判定线索」正则匹配合同正文，命中即生成风险提示，不改变要素完整度。') + '</div>';
    }
    function renderCatalogRows() {
      var box = host.querySelector('#raCatalogRows');
      if (!box) { renderBody(); return; }
      var html = catalogHtml();
      var tmp = document.createElement('div');
      tmp.innerHTML = html;
      box.innerHTML = tmp.querySelector('#raCatalogRows').innerHTML;
    }

    function draftsHtml() {
      var rows = st.drafts.length ? st.drafts.map(function (draft) {
        var payload = draft.payload || {};
        var ruleId = payload.id || draft.applied_id || '';
        var ops = '';
        if (draft.status === 'draft') {
          ops = '<button type="button" class="sm" data-ra-act="edit" data-id="' + esc(draft.id) + '">编辑</button>' +
            (st.isAdmin ? '<button type="button" class="sm primary" data-ra-act="approve" data-id="' + esc(draft.id) + '">确认生效</button>' +
              '<button type="button" class="sm" data-ra-act="reject" data-id="' + esc(draft.id) + '">驳回</button>' : '') +
            '<button type="button" class="sm" data-ra-act="delete" data-id="' + esc(draft.id) + '">删除</button>';
        } else {
          ops = '<span class="ra-muted">' + esc(draft.decided_by || '—') + ' · ' + fmtTime(draft.decided_at) + '</span>';
        }
        return '<tr><td class="num">' + esc(ruleId || '—') + '</td><td title="' + esc(draft.title) + '">' + esc(draft.title || '（未命名）') + '</td>' +
          '<td>' + (draft.kind === 'revise' ? '修订' : '新建') + '</td>' +
          '<td><span class="st ' + (draft.status === 'approved' ? 'ok' : (draft.status === 'rejected' ? 'arch' : 'todo')) + '">' +
          esc(DRAFT_LABELS[draft.status] || draft.status) + '</span></td>' +
          '<td>' + esc(draft.created_by || '—') + '</td><td>' + fmtTime(draft.updated_at) + '</td>' +
          '<td class="ra-ops">' + ops + '</td></tr>' +
          (draft.note || draft.backup ? '<tr class="ra-sub"><td colspan="7">' +
            (draft.note ? '备注：' + esc(draft.note) + '　' : '') +
            (draft.backup ? '备份：<code>' + esc(draft.backup) + '</code>' : '') + '</td></tr>' : '');
      }).join('') : '<tr><td colspan="7" class="ra-empty">暂无草稿。点击右上角「新建规则草稿」开始制定规则。</td></tr>';
      return '<div class="ra-table-wrap"><table class="grid ra-table"><thead><tr>' +
        '<th>规则编号</th><th>标题</th><th>类型</th><th>状态</th><th>创建人</th><th>更新时间</th><th>操作</th>' +
        '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
        '<div class="ra-foot">草稿不会影响线上口径；确认生效需要管理员权限，写入前自动备份当前规则集。</div>';
    }

    function candidatesHtml() {
      var rows = st.candidates.length ? st.candidates.map(function (item) {
        var ops = '';
        if (item.status === 'pending') {
          ops = (st.isAdmin ? '<button type="button" class="sm primary" data-ra-act="candidate-accept" data-id="' + esc(item.id) + '">接受</button>' +
            '<button type="button" class="sm" data-ra-act="candidate-reject" data-id="' + esc(item.id) + '">驳回</button>' : '') +
            '<button type="button" class="sm" data-ra-act="candidate-draft" data-id="' + esc(item.id) + '">转为草稿</button>';
        } else {
          ops = '<button type="button" class="sm" data-ra-act="candidate-draft" data-id="' + esc(item.id) + '">转为草稿</button>';
        }
        var sample = (item.samples || [])[0] || {};
        return '<tr><td title="' + esc(item.title) + '">' + esc(item.title) + '</td>' +
          '<td>' + esc(item.dimension || '—') + '</td>' +
          '<td class="num">' + (item.occurrences || 1) + '</td>' +
          '<td><span class="st ' + (item.status === 'accepted' ? 'ok' : (item.status === 'rejected' ? 'arch' : 'todo')) + '">' +
          esc({pending: '待决策', accepted: '已接受', rejected: '已驳回'}[item.status] || item.status) + '</span></td>' +
          '<td class="ra-basis" title="' + esc(sample.evidence || '') + '">' + esc(sample.evidence || '—') + '</td>' +
          '<td class="ra-ops">' + ops + '</td></tr>';
      }).join('') : '<tr><td colspan="6" class="ra-empty">暂无规则候选。人工确认的内涵质控结论会自动沉淀到这里。</td></tr>';
      return '<div class="ra-table-wrap"><table class="grid ra-table"><thead><tr>' +
        '<th>问题标题</th><th>维度</th><th>出现次数</th><th>状态</th><th>证据样例</th><th>操作</th>' +
        '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
        '<div class="ra-foot">候选来自人工确认的模型结论，同一问题跨病例自动去重；接受或驳回都不改变评分，转为草稿后才进入规则制定流程。</div>';
    }

    function docsHtml() {
      var rows = st.docs.length ? st.docs.map(function (doc) {
        return '<tr><td title="' + esc(doc.title) + '">' + esc(doc.title) + '</td>' +
          '<td>' + esc(doc.domain === 'shared' ? '通用' : (isRecord ? '病历质控' : '合同审核')) + '</td>' +
          '<td class="num">' + esc(doc.version || '—') + '</td>' +
          '<td>' + esc(doc.source || '—') + '</td><td>' + fmtTime(doc.updated_at) + '</td>' +
          '<td class="ra-ops"><button type="button" class="sm" data-ra-act="doc-view" data-id="' + esc(doc.id) + '">查看</button></td></tr>';
      }).join('') : '<tr><td colspan="6" class="ra-empty">暂无规则文档</td></tr>';
      return '<div class="ra-toolbar"><span class="ra-muted">规则依据、规范原文与口径说明</span><span class="spacer"></span>' +
        (st.isAdmin ? '<button type="button" class="sm" data-ra-act="doc-new">新增文档</button>' : '') + '</div>' +
        '<div class="ra-table-wrap"><table class="grid ra-table"><thead><tr>' +
        '<th>标题</th><th>范围</th><th>版本</th><th>来源</th><th>更新时间</th><th>操作</th>' +
        '</tr></thead><tbody>' + rows + '</tbody></table></div>';
    }

    function auditHtml() {
      var target = isRecord ? 'registry.json' : 'contract_custom_rules.json';
      var backups = st.backups.filter(function (item) { return item.target === target; });
      var backupRows = backups.length ? backups.slice(0, 12).map(function (item) {
        return '<tr><td class="num">' + esc(item.created_at) + '</td><td class="num"><code>' + esc(item.name) + '</code></td>' +
          '<td class="num">' + Math.max(1, Math.round(item.size / 1024)) + ' KB</td>' +
          '<td class="ra-ops">' + (st.isAdmin ? '<button type="button" class="sm" data-ra-act="restore" data-id="' + esc(item.name) + '">回滚到此版本</button>' : '') + '</td></tr>';
      }).join('') : '<tr><td colspan="4" class="ra-empty">暂无备份，首次确认生效后自动生成</td></tr>';
      var logs = st.audit.length ? st.audit.slice(0, 60).map(function (log) {
        return '<tr><td class="num">' + fmtTime(log.created_at) + '</td><td>' + esc(log.username || '—') + '</td>' +
          '<td>' + esc(AUDIT_LABELS[log.action] || log.action) + '</td><td class="ra-basis">' + esc(log.detail || '—') + '</td></tr>';
      }).join('') : '<tr><td colspan="4" class="ra-empty">' +
        (st.auditDenied ? '当前账号无审计查看权限' : '暂无规则变更记录') + '</td></tr>';
      return '<div class="ra-split"><section><h4>备份与回滚</h4><div class="ra-table-wrap"><table class="grid ra-table">' +
        '<thead><tr><th>备份时间</th><th>备份文件</th><th>大小</th><th>操作</th></tr></thead><tbody>' + backupRows + '</tbody></table></div>' +
        '<div class="ra-foot">回滚会用所选备份覆盖当前规则集，并立即重新加载；回滚同样记入变更记录。</div></section>' +
        '<section><h4>变更记录</h4><div class="ra-table-wrap"><table class="grid ra-table">' +
        '<thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>说明</th></tr></thead><tbody>' + logs + '</tbody></table></div></section></div>';
    }

    /* ---------- 草稿表单 ---------- */
    function dialogShell() {
      return '<div class="ra-mask" id="raMask" hidden><div class="ra-dialog" role="dialog" aria-modal="true">' +
        '<div class="ra-dialog-head"><b id="raDialogTitle">规则草稿</b>' +
        '<button type="button" class="ra-x" data-ra-act="close" aria-label="关闭">×</button></div>' +
        '<div class="ra-dialog-body" id="raDialogBody"></div>' +
        '<div class="ra-dialog-foot"><span class="ra-error" id="raError"></span><span class="spacer"></span>' +
        '<button type="button" data-ra-act="close">取消</button>' +
        '<button type="button" class="primary" id="raSave" data-ra-act="save">保存草稿</button></div></div></div>';
    }
    function field(label, inner, hint, wide) {
      return '<label class="ra-field' + (wide ? ' wide' : '') + '"><span>' + esc(label) + '</span>' + inner +
        (hint ? '<i>' + esc(hint) + '</i>' : '') + '</label>';
    }
    function input(name, value, attrs) {
      return '<input data-f="' + name + '" value="' + esc(value == null ? '' : value) + '" ' + (attrs || '') + '>';
    }
    function textarea(name, value, rows, attrs) {
      return '<textarea data-f="' + name + '" rows="' + (rows || 3) + '" ' + (attrs || '') + '>' + esc(value == null ? '' : value) + '</textarea>';
    }
    function select(name, value, items) {
      return '<select data-f="' + name + '">' + items.map(function (item) {
        return '<option value="' + esc(item[0]) + '"' + (String(item[0]) === String(value) ? ' selected' : '') + '>' + esc(item[1]) + '</option>';
      }).join('') + '</select>';
    }
    function recordForm(p, locked) {
      var dims = [];
      st.catalog.forEach(function (row) { if (row.dimension && dims.indexOf(row.dimension) < 0) dims.push(row.dimension); });
      return '<div class="ra-form">' +
        field('规则编号', input('id', p.id, locked ? 'readonly' : 'placeholder="例如 R-DOC-01"'), locked ? '修订时编号不可改' : '大写字母、数字与连字符') +
        field('质控点', input('name', p.name, 'placeholder="缺陷描述，例如 首次病程记录未在8小时内完成"'), '', true) +
        '<input type="hidden" data-f="section_key" value="' + esc(p.section_key || '') + '">' +
        field('质控维度', input('dimension', p.dimension, 'list="raDims" placeholder="例如 及时性"') +
          '<datalist id="raDims">' + dims.map(function (d) { return '<option value="' + esc(d) + '">'; }).join('') + '</datalist>') +
        field('扣分', input('deduction', p.deduction == null ? 0 : p.deduction, 'type="number" min="0" max="100" step="0.5"'), '0 表示只提示不扣分') +
        field('单项否决', '<span class="ra-check"><input type="checkbox" data-f="veto"' + (p.veto ? ' checked' : '') + '> 命中即按单项否决处理</span>') +
        field('规则类型', select('origin', p.origin || 'rule', [['rule', '形式规则'], ['llm', '内涵判断'], ['insurance', '医保提示']]), locked ? '修订时沿用现有类型' : '') +
        field('证据类型', select('evidence_kind', p.evidence_kind || 'hard', [['hard', '硬证据（可确定性判定）'], ['judgement', '判断型（需人工确认）']])) +
        field('依据', textarea('source', p.source, 3, 'placeholder="院内评分表条款、规范或医保口径原文"'), '', true) +
        field('等级条款', input('grade_clause', p.grade_clause, 'placeholder="选填，例如 单项否决合并扣10分且不得评为甲级"'), '', true) +
        field('版本', input('version', p.version || today())) +
        field('生效日期', input('effective_from', p.effective_from || today(), 'placeholder="YYYY-MM-DD"')) +
        field('规则编码', input('rule_code', p.rule_code || '', locked ? 'readonly' : 'placeholder="选填，对应判定逻辑标识"'),
          locked ? '留空则沿用现有判定逻辑' : '未接入判定逻辑的规则只会出现在目录中，不会命中病历') +
        '</div>';
    }
    function contractForm(p, locked) {
      return '<div class="ra-form">' +
        field('规则编号', input('id', p.id, locked ? 'readonly' : 'placeholder="CTR-CUSTOM-01"'), locked ? '修订时编号不可改' : '以 CTR- 开头') +
        field('规则名称', input('title', p.title, 'placeholder="例如 缺少争议解决条款"')) +
        field('分类', input('category', p.category || '自定义规则')) +
        field('风险等级', select('severity', p.severity || 'medium', [['high', '高风险'], ['medium', '中风险'], ['low', '低风险']])) +
        field('判定线索', textarea('pattern', p.pattern, 2, 'placeholder="正则表达式，例如 争议.{0,6}(?:解决|处理)方式"'), '命中即生成风险提示，不改变要素完整度', true) +
        field('风险解释', textarea('explanation', p.explanation, 3), '', true) +
        field('处理建议', textarea('suggestion', p.suggestion, 2), '', true) +
        field('依据', input('source', p.source, 'placeholder="选填，例如 民法典合同编相关条款"'), '', true) +
        '</div>';
    }
    function openForm(form) {
      st.form = form;
      st.docForm = false;
      var mask = host.querySelector('#raMask');
      var body = host.querySelector('#raDialogBody');
      var locked = form.kind === 'revise' || form.mode === 'edit';
      host.querySelector('#raDialogTitle').textContent =
        form.mode === 'edit' ? '编辑规则草稿' : (form.kind === 'revise' ? '修订现有规则' : '新建规则草稿');
      body.innerHTML = isRecord ? recordForm(form.payload, locked) : contractForm(form.payload, locked);
      host.querySelector('#raSave').textContent = '保存草稿';
      host.querySelector('#raSave').hidden = false;
      host.querySelector('#raError').textContent = '';
      mask.hidden = false;
    }
    function closeDialog() {
      var mask = host.querySelector('#raMask');
      if (mask) mask.hidden = true;
      st.form = null;
      st.docForm = false;
    }
    function collect() {
      var body = host.querySelector('#raDialogBody');
      var out = {};
      body.querySelectorAll('[data-f]').forEach(function (el) {
        var key = el.getAttribute('data-f');
        out[key] = el.type === 'checkbox' ? el.checked : el.value;
      });
      return out;
    }
    function payloadOf(raw) {
      if (isRecord) {
        return {
          id: raw.id, name: raw.name, section_key: raw.section_key, dimension: raw.dimension,
          deduction: Number(raw.deduction || 0), veto: !!raw.veto, origin: raw.origin,
          evidence_kind: raw.evidence_kind, source: raw.source, grade_clause: raw.grade_clause,
          version: raw.version, effective_from: raw.effective_from, rule_code: raw.rule_code
        };
      }
      return {
        id: raw.id, title: raw.title, category: raw.category, severity: raw.severity,
        pattern: raw.pattern, explanation: raw.explanation, suggestion: raw.suggestion, source: raw.source
      };
    }
    function blankPayload() {
      if (isRecord) {
        return {id: '', name: '', section_key: (st.sections[0] || {}).key || '', dimension: '', deduction: 0,
                veto: false, origin: 'rule', evidence_kind: 'hard', source: '', grade_clause: '',
                version: today(), effective_from: today(), rule_code: ''};
      }
      return {id: '', title: '', category: '自定义规则', severity: 'medium', pattern: '',
              explanation: '', suggestion: '', source: ''};
    }
    function payloadFromRow(row) {
      if (isRecord) {
        return {id: row.id, name: row.title, section_key: row.sectionKey, dimension: row.dimension,
                deduction: row.deduction, veto: row.veto, origin: row.origin, evidence_kind: row.evidence_kind,
                source: row.source, grade_clause: row.grade_clause, version: row.ruleVersion || today(),
                effective_from: today(), rule_code: ''};
      }
      return {id: row.id, title: row.title, category: row.group, severity: row.dimension,
              pattern: row.pattern, explanation: row.explanation, suggestion: row.suggestion, source: row.source};
    }
    function payloadFromCandidate(item) {
      return {id: 'R-CAND-' + String(item.id).slice(-6).toUpperCase(), name: item.title,
              section_key: sectionKeyOf(item.section) || (st.sections[0] || {}).key || '',
              dimension: item.dimension || '', deduction: 0, veto: false, origin: 'llm',
              evidence_kind: 'judgement',
              source: item.source || ('沉淀自内涵质控 ' + (item.origin_rule_id || '') + '（' + (item.occurrences || 1) + ' 次人工确认），规范依据待补充'),
              grade_clause: '', version: today(), effective_from: today(), rule_code: ''};
    }

    /* ---------- 文档 ---------- */
    function openDocView(doc) {
      st.form = null;
      st.docForm = false;
      host.querySelector('#raDialogTitle').textContent = doc.title || '规则文档';
      host.querySelector('#raDialogBody').innerHTML = '<div class="ra-doc-meta">' +
        '<span>版本 ' + esc(doc.version || '—') + '</span><span>来源 ' + esc(doc.source || '—') + '</span>' +
        '<span>更新 ' + fmtTime(doc.updated_at) + '</span></div>' +
        '<pre class="ra-doc">' + esc(doc.content || '') + '</pre>';
      host.querySelector('#raSave').hidden = true;
      host.querySelector('#raError').textContent = '';
      host.querySelector('#raMask').hidden = false;
    }
    function openDocForm() {
      st.docForm = true;
      st.form = null;
      host.querySelector('#raDialogTitle').textContent = '新增规则文档';
      host.querySelector('#raDialogBody').innerHTML = '<div class="ra-form">' +
        field('标题', input('title', '')) +
        field('版本', input('version', '1.0')) +
        field('来源', input('source', '', 'placeholder="规范名称或院内文件"')) +
        field('标签', input('tags', '', 'placeholder="选填，逗号分隔"')) +
        field('内容', textarea('content', '', 10), '', true) + '</div>';
      host.querySelector('#raSave').textContent = '保存文档';
      host.querySelector('#raSave').hidden = false;
      host.querySelector('#raError').textContent = '';
      host.querySelector('#raMask').hidden = false;
    }

    /* ---------- 动作 ---------- */
    function setBusy(flag) {
      st.busy = flag;
      host.querySelectorAll('#raMask button').forEach(function (button) { button.disabled = flag; });
    }
    function showError(message) {
      var box = host.querySelector('#raError');
      if (box) box.textContent = message || '';
    }
    async function saveDraft() {
      var raw = collect();
      var payload = payloadOf(raw);
      setBusy(true);
      try {
        if (st.form && st.form.mode === 'edit') {
          await jsonPost('/api/rule-drafts/' + encodeURIComponent(st.form.draftId), {title: '', payload: payload}, 'PATCH');
          toast('草稿已更新');
        } else {
          await jsonPost('/api/rule-drafts', {domain: domain, kind: st.form ? st.form.kind : 'new', title: '', payload: payload});
          toast('草稿已保存，确认生效前不影响线上口径');
        }
        closeDialog();
        st.tab = 'drafts';
        await loadDrafts();
        await loadAudit();
        render();
      } catch (error) {
        showError(error.message);
      } finally { setBusy(false); }
    }
    async function saveDoc() {
      var raw = collect();
      setBusy(true);
      try {
        await jsonPost('/api/knowledge-base/documents', {
          domain: domain, title: raw.title || '', content: raw.content || '', source: raw.source || '',
          version: raw.version || '1.0', status: 'active', tags: raw.tags || '', supersedes_id: ''
        });
        closeDialog();
        await loadDocs();
        await loadAudit();
        render();
        toast('规则文档已保存');
      } catch (error) {
        showError(error.message);
      } finally { setBusy(false); }
    }
    async function decide(draftId, action) {
      var draft = st.drafts.filter(function (item) { return item.id === draftId; })[0];
      if (!draft) return;
      if (action === 'approve') {
        var ok = window.confirm('确认生效后，规则「' + (draft.title || draft.id) + '」将写入规则集并立即影响' +
          (isRecord ? '病历质控与评分' : '合同审核') + '口径。\n系统会先备份当前规则集，可随时回滚。\n\n确认生效？');
        if (!ok) return;
      }
      var note = action === 'reject' ? (window.prompt('驳回说明（选填）') || '') : '';
      try {
        await jsonPost('/api/rule-drafts/' + encodeURIComponent(draftId) + '/decision', {action: action, note: note});
        toast(action === 'approve' ? '规则已生效，规则集已备份' : '草稿已驳回');
        await refresh();
        if (options.onChange) options.onChange();
      } catch (error) { toast(error.message); }
    }
    async function removeDraft(draftId) {
      if (!window.confirm('删除该草稿？未生效的草稿删除后不可恢复。')) return;
      try {
        await api('/api/rule-drafts/' + encodeURIComponent(draftId), {method: 'DELETE'});
        toast('草稿已删除');
        await loadDrafts();
        await loadAudit();
        render();
      } catch (error) { toast(error.message); }
    }
    async function restoreBackup(name) {
      if (!window.confirm('回滚后，当前规则集会被备份 ' + name + ' 覆盖，并立即重新加载。\n\n确认回滚？')) return;
      try {
        await jsonPost('/api/rule-set/restore', {backup: name});
        toast('已回滚到所选备份');
        await refresh();
        if (options.onChange) options.onChange();
      } catch (error) { toast(error.message); }
    }
    async function decideCandidate(candidateId, action) {
      var note = action === 'reject' ? (window.prompt('驳回说明（选填）') || '') : '';
      try {
        var data = await jsonPost('/api/rule-candidates/' + encodeURIComponent(candidateId) + '/decision', {action: action, note: note});
        toast(action === 'accept' ? '候选已接受，可转为规则草稿' : '候选已驳回');
        await loadCandidates();
        await loadAudit();
        render();
        return data;
      } catch (error) { toast(error.message); }
    }
    async function viewDoc(docId) {
      try {
        var doc = await api('/api/knowledge-base/documents/' + encodeURIComponent(docId));
        openDocView(doc);
      } catch (error) { toast(error.message); }
    }

    function onClick(event) {
      var tab = event.target.closest('[data-ra-tab]');
      if (tab) { st.tab = tab.getAttribute('data-ra-tab'); render(); return; }
      var origin = event.target.closest('[data-ra-origin]');
      if (origin) { st.origin = origin.getAttribute('data-ra-origin'); renderBody(); return; }
      var act = event.target.closest('[data-ra-act]');
      if (!act) {
        if (event.target.classList && event.target.classList.contains('ra-mask')) closeDialog();
        return;
      }
      var name = act.getAttribute('data-ra-act');
      var id = act.getAttribute('data-id');
      if (name === 'new') openForm({mode: 'new', kind: 'new', payload: blankPayload()});
      else if (name === 'revise') {
        var row = st.catalog.filter(function (item) { return item.id === id; })[0];
        if (row) openForm({mode: 'new', kind: 'revise', payload: payloadFromRow(row)});
      } else if (name === 'edit') {
        var draft = st.drafts.filter(function (item) { return item.id === id; })[0];
        if (draft) openForm({mode: 'edit', kind: draft.kind, draftId: draft.id, payload: Object.assign({}, draft.payload)});
      } else if (name === 'approve') decide(id, 'approve');
      else if (name === 'reject') decide(id, 'reject');
      else if (name === 'delete') removeDraft(id);
      else if (name === 'restore') restoreBackup(id);
      else if (name === 'candidate-accept') decideCandidate(id, 'accept');
      else if (name === 'candidate-reject') decideCandidate(id, 'reject');
      else if (name === 'candidate-draft') {
        var candidate = st.candidates.filter(function (item) { return item.id === id; })[0];
        if (candidate) openForm({mode: 'new', kind: 'new', payload: payloadFromCandidate(candidate)});
      } else if (name === 'doc-view') viewDoc(id);
      else if (name === 'doc-new') openDocForm();
      else if (name === 'close') closeDialog();
      else if (name === 'save') { if (st.docForm) saveDoc(); else saveDraft(); }
    }
    function onInput(event) {
      if (event.target.id === 'raQuery') {
        st.query = event.target.value;
        renderCatalogRows();
      }
    }
    host.addEventListener('click', onClick);
    host.addEventListener('input', onInput);
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && host.querySelector('#raMask') && !host.querySelector('#raMask').hidden) closeDialog();
    });

    host.innerHTML = '<div class="ra"><div class="ra-empty">正在加载规则制定数据…</div></div>';
    loadUser().then(refresh);
    return {refresh: refresh, openTab: function (tab) { st.tab = tab; render(); }};
  }

  window.RuleAuthoring = {mount: mount, RECORD: RECORD, CONTRACT: CONTRACT};
})();
