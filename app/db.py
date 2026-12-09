"""SQLite 持久化：病例、质控任务、缺陷、人工复核。"""
import json, sqlite3, uuid, datetime, hashlib
from . import config


def _now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _conn():
    c = sqlite3.connect(config.DB_PATH, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA foreign_keys=ON')
    return c


def init_db():
    with _conn() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS cases(
            id TEXT PRIMARY KEY, patient_name TEXT, record_no TEXT, dept TEXT,
            source TEXT, page_count INTEGER DEFAULT 0, status TEXT, created_at TEXT,
            meta TEXT
        );
        CREATE TABLE IF NOT EXISTS runs(
            id TEXT PRIMARY KEY, case_id TEXT, status TEXT, stage TEXT,
            progress REAL DEFAULT 0, mode TEXT, started_at TEXT, finished_at TEXT,
            error TEXT, stages TEXT, result TEXT
        );
        CREATE TABLE IF NOT EXISTS findings(
            id TEXT PRIMARY KEY, run_id TEXT, case_id TEXT, rule_id TEXT,
            section TEXT, dimension TEXT, title TEXT, severity TEXT,
            deduction REAL, grade_clause TEXT, page INTEGER, doc TEXT,
            evidence TEXT, analysis TEXT, suggestion TEXT, source TEXT,
            confidence REAL, origin TEXT, sort_order INTEGER,
            review_status TEXT DEFAULT 'pending', review_note TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_runs_case ON runs(case_id);
        CREATE INDEX IF NOT EXISTS idx_findings_run ON findings(run_id);
        CREATE TABLE IF NOT EXISTS users(
            id TEXT PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT,
            display_name TEXT, role TEXT, dept TEXT, status TEXT DEFAULT 'active',
            must_change INTEGER DEFAULT 0, created_at TEXT, last_login_at TEXT
        );
        CREATE TABLE IF NOT EXISTS audit_logs(
            id TEXT PRIMARY KEY, user_id TEXT, username TEXT, action TEXT,
            target_type TEXT, target_id TEXT, detail TEXT, ip TEXT, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS finding_reviews(
            id TEXT PRIMARY KEY, finding_id TEXT, run_id TEXT, action TEXT,
            note TEXT, user_id TEXT, username TEXT, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS rule_candidates(
            id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE, title TEXT, section TEXT,
            dimension TEXT, source TEXT, origin_rule_id TEXT,
            occurrences INTEGER DEFAULT 1, samples TEXT, status TEXT DEFAULT 'pending',
            note TEXT DEFAULT '', decided_by TEXT DEFAULT '', decided_at TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_rule_candidates_status
            ON rule_candidates(status, occurrences DESC);
        CREATE TABLE IF NOT EXISTS result_versions(
            id TEXT PRIMARY KEY, run_id TEXT, version INTEGER, score REAL, grade TEXT,
            veto_count INTEGER DEFAULT 0, snapshot TEXT, note TEXT,
            user_id TEXT, username TEXT, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS reports(
            id TEXT PRIMARY KEY, run_id TEXT, version INTEGER,
            html_path TEXT, docx_path TEXT, created_at TEXT,
            UNIQUE(run_id, version)
        );
        CREATE TABLE IF NOT EXISTS batches(
            id TEXT PRIMARY KEY, name TEXT, status TEXT, total INTEGER DEFAULT 0,
            done INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, case_ids TEXT,
            mode TEXT, created_by TEXT, created_at TEXT, finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS case_documents(
            id TEXT PRIMARY KEY, case_id TEXT, seq INTEGER, filename TEXT,
            file_path TEXT, size INTEGER DEFAULT 0, sha256 TEXT, doc_type TEXT DEFAULT 'auto',
            page_start INTEGER, page_end INTEGER, pages INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending', error TEXT, created_at TEXT,
            source_system TEXT DEFAULT '', external_id TEXT DEFAULT '',
            doc_status TEXT DEFAULT 'final', doc_time TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS contract_reviews(
            id TEXT PRIMARY KEY, filename TEXT, file_path TEXT, text_path TEXT,
            size INTEGER DEFAULT 0, sha256 TEXT, contract_type TEXT DEFAULT '',
            status TEXT DEFAULT 'pending', progress REAL DEFAULT 0, result TEXT,
            error TEXT, created_by TEXT, owner_id TEXT DEFAULT '', created_at TEXT,
            updated_at TEXT, finished_at TEXT, run_token TEXT DEFAULT '',
            UNIQUE(sha256)
        );
        CREATE INDEX IF NOT EXISTS idx_contract_reviews_hash ON contract_reviews(sha256);
        CREATE TABLE IF NOT EXISTS contract_findings(
            id TEXT PRIMARY KEY, review_id TEXT REFERENCES contract_reviews(id) ON DELETE CASCADE,
            rule_id TEXT, title TEXT, category TEXT, severity TEXT, status TEXT,
            evidence TEXT, explanation TEXT, suggestion TEXT, confidence REAL,
            needs_human_review INTEGER DEFAULT 1, review_status TEXT DEFAULT 'pending',
            review_note TEXT, reviewer TEXT, reviewed_at TEXT, sort_order INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_contract_findings_review ON contract_findings(review_id);
        CREATE TABLE IF NOT EXISTS contract_review_versions(
            id TEXT PRIMARY KEY,
            review_id TEXT REFERENCES contract_reviews(id) ON DELETE CASCADE,
            version INTEGER, result TEXT, snapshot TEXT, note TEXT, user_id TEXT,
            username TEXT, created_at TEXT, UNIQUE(review_id, version)
        );
        CREATE TABLE IF NOT EXISTS knowledge_documents(
            id TEXT PRIMARY KEY, domain TEXT, title TEXT, source TEXT,
            version TEXT, status TEXT DEFAULT 'active', content TEXT, tags TEXT,
            sha256 TEXT, is_current INTEGER DEFAULT 1, supersedes_id TEXT DEFAULT '',
            created_by TEXT, created_at TEXT, updated_at TEXT,
            UNIQUE(domain, title, version)
        );
        CREATE INDEX IF NOT EXISTS idx_knowledge_domain ON knowledge_documents(domain, is_current);
        CREATE INDEX IF NOT EXISTS idx_knowledge_title ON knowledge_documents(title, version);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_current
            ON knowledge_documents(domain, title) WHERE is_current=1;
        CREATE INDEX IF NOT EXISTS idx_docs_case ON case_documents(case_id);
        CREATE TABLE IF NOT EXISTS rule_drafts(
            id TEXT PRIMARY KEY, domain TEXT, kind TEXT DEFAULT 'new', title TEXT,
            payload TEXT, status TEXT DEFAULT 'draft', note TEXT DEFAULT '',
            created_by TEXT DEFAULT '', created_at TEXT, updated_at TEXT,
            decided_by TEXT DEFAULT '', decided_at TEXT, applied_id TEXT DEFAULT '',
            backup TEXT DEFAULT '', applied_at TEXT DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_rule_drafts_domain
            ON rule_drafts(domain, status, updated_at DESC);
        ''')
        cols = [r[1] for r in c.execute('PRAGMA table_info(findings)').fetchall()]
        if 'comparisons' not in cols:
            c.execute('ALTER TABLE findings ADD COLUMN comparisons TEXT')
        if 'veto' not in cols:
            c.execute('ALTER TABLE findings ADD COLUMN veto INTEGER DEFAULT 0')
        if 'reviewer' not in cols:
            c.execute('ALTER TABLE findings ADD COLUMN reviewer TEXT')
        if 'reviewed_at' not in cols:
            c.execute('ALTER TABLE findings ADD COLUMN reviewed_at TEXT')
        rcols = [r[1] for r in c.execute('PRAGMA table_info(runs)').fetchall()]
        if 'version' not in rcols:
            c.execute('ALTER TABLE runs ADD COLUMN version INTEGER DEFAULT 1')
        # 就诊级接入字段：旧病例默认视为已归集，可直接质控
        ccols = [r[1] for r in c.execute('PRAGMA table_info(cases)').fetchall()]
        for col, ddl in (
            ('visit_no', "TEXT DEFAULT ''"),
            ('visit_type', "TEXT DEFAULT 'inpatient'"),
            ('admission_date', "TEXT DEFAULT ''"),
            ('discharge_date', "TEXT DEFAULT ''"),
            ('intake_status', "TEXT DEFAULT 'ready'"),
            ('visit_status', "TEXT DEFAULT 'in_hospital'"),
        ):
            if col not in ccols:
                c.execute(f'ALTER TABLE cases ADD COLUMN {col} {ddl}')
        contract_cols = [r[1] for r in c.execute('PRAGMA table_info(contract_reviews)').fetchall()]
        for col, ddl in (
            ('owner_id', "TEXT DEFAULT ''"),
            ('run_token', "TEXT DEFAULT ''"),
            ('mode', "TEXT DEFAULT 'rules'"),
        ):
            if col not in contract_cols:
                c.execute(f'ALTER TABLE contract_reviews ADD COLUMN {col} {ddl}')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_contract_reviews_sha ON contract_reviews(sha256)')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_version'
                  ' ON knowledge_documents(domain,title,version)')
        c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_current
                    ON knowledge_documents(domain,title) WHERE is_current=1''')
        dcols = [r[1] for r in c.execute('PRAGMA table_info(case_documents)').fetchall()]
        for col, ddl in (
            ('source_system', "TEXT DEFAULT ''"),
            ('external_id', "TEXT DEFAULT ''"),
            ('doc_status', "TEXT DEFAULT 'final'"),
            ('doc_time', "TEXT DEFAULT ''"),
        ):
            if col not in dcols:
                c.execute(f'ALTER TABLE case_documents ADD COLUMN {col} {ddl}')


def _case(row):
    if not row:
        return None
    d = dict(row)
    d['meta'] = json.loads(d.get('meta') or '{}')
    return d


def _run(row):
    if not row:
        return None
    d = dict(row)
    d['stages'] = json.loads(d.get('stages') or '[]')
    d['result'] = json.loads(d.get('result') or '{}')
    return d


def create_case(patient_name='', record_no='', dept='', source='upload', meta=None,
                visit_no='', visit_type='inpatient', admission_date='', discharge_date='',
                intake_status='collecting'):
    cid = 'case-' + uuid.uuid4().hex[:10]
    with _conn() as c:
        c.execute('INSERT INTO cases(id,patient_name,record_no,dept,source,page_count,status,created_at,meta,'
                  'visit_no,visit_type,admission_date,discharge_date,intake_status)'
                  ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (cid, patient_name, record_no, dept, source, 0, 'created', _now(),
                   json.dumps(meta or {}, ensure_ascii=False),
                   visit_no, visit_type, admission_date, discharge_date, intake_status))
    return cid


def update_case(cid, **kw):
    if not kw:
        return
    fields, vals = [], []
    for k, v in kw.items():
        if k == 'meta':
            v = json.dumps(v, ensure_ascii=False)
        fields.append(f'{k}=?')
        vals.append(v)
    vals.append(cid)
    with _conn() as c:
        c.execute(f'UPDATE cases SET {",".join(fields)} WHERE id=?', vals)


def get_case(cid):
    with _conn() as c:
        return _case(c.execute('SELECT * FROM cases WHERE id=?', (cid,)).fetchone())


def list_cases():
    with _conn() as c:
        rows = c.execute('SELECT * FROM cases ORDER BY created_at DESC').fetchall()
        out = []
        for r in rows:
            d = _case(r)
            latest = c.execute(
                'SELECT id,status,progress,result,started_at FROM runs WHERE case_id=? ORDER BY started_at DESC LIMIT 1',
                (d['id'],)).fetchone()
            if latest:
                res = json.loads(latest['result'] or '{}')
                d['latest_run'] = {'id': latest['id'], 'status': latest['status'],
                                   'progress': latest['progress'], 'started_at': latest['started_at'],
                                   'score': res.get('score'), 'grade': res.get('grade')}
                if latest['status'] == 'done':
                    d['latest_run']['pending'] = c.execute(
                        "SELECT COUNT(*) n FROM findings WHERE run_id=? AND review_status='pending'",
                        (latest['id'],)).fetchone()['n']
            else:
                d['latest_run'] = None
            out.append(d)
        return out


def delete_case(cid):
    with _conn() as c:
        rids = [r['id'] for r in c.execute('SELECT id FROM runs WHERE case_id=?', (cid,)).fetchall()]
        for rid in rids:
            c.execute('DELETE FROM result_versions WHERE run_id=?', (rid,))
            c.execute('DELETE FROM reports WHERE run_id=?', (rid,))
            c.execute('DELETE FROM finding_reviews WHERE run_id=?', (rid,))
            c.execute('DELETE FROM audit_logs WHERE target_id=?', (rid,))
        c.execute('DELETE FROM findings WHERE case_id=?', (cid,))
        c.execute('DELETE FROM runs WHERE case_id=?', (cid,))
        c.execute('DELETE FROM case_documents WHERE case_id=?', (cid,))
        c.execute('DELETE FROM cases WHERE id=?', (cid,))


# ---------------- 就诊归集与文书 ----------------
def find_case_by_visit(visit_no):
    """按院内就诊号（住院号/门诊号）匹配最近一次尚未删除的就诊。"""
    visit_no = (visit_no or '').strip()
    if not visit_no:
        return None
    with _conn() as c:
        row = c.execute('SELECT * FROM cases WHERE visit_no=? ORDER BY created_at DESC LIMIT 1',
                        (visit_no,)).fetchone()
        return _case(row)


def _document(row):
    return dict(row) if row else None


def add_document(case_id, filename, file_path, size=0, sha256='', doc_type='auto',
                 source_system='', external_id='', doc_status='final', doc_time=''):
    did = 'doc-' + uuid.uuid4().hex[:10]
    with _conn() as c:
        seq = c.execute('SELECT COALESCE(MAX(seq),0)+1 n FROM case_documents WHERE case_id=?',
                        (case_id,)).fetchone()['n']
        c.execute('INSERT INTO case_documents(id,case_id,seq,filename,file_path,size,sha256,doc_type,'
                  'status,created_at,source_system,external_id,doc_status,doc_time)'
                  ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (did, case_id, seq, filename, file_path, size, sha256, doc_type, 'pending', _now(),
                   source_system, external_id, doc_status or 'final', doc_time))
    return get_document(did)


def get_document(did):
    with _conn() as c:
        return _document(c.execute('SELECT * FROM case_documents WHERE id=?', (did,)).fetchone())


def list_documents(case_id):
    with _conn() as c:
        return [_document(r) for r in c.execute(
            'SELECT * FROM case_documents WHERE case_id=? ORDER BY seq, created_at', (case_id,)).fetchall()]


def find_document_by_hash(case_id, sha256):
    if not sha256:
        return None
    with _conn() as c:
        return _document(c.execute('SELECT * FROM case_documents WHERE case_id=? AND sha256=? LIMIT 1',
                                   (case_id, sha256)).fetchone())


def find_document_by_external(case_id, source_system, external_id):
    """按来源系统 + 其内部文书 ID 幂等：同一份文书重复推送不重复归集。"""
    if not source_system or not external_id:
        return None
    with _conn() as c:
        return _document(c.execute(
            'SELECT * FROM case_documents WHERE case_id=? AND source_system=? AND external_id=? LIMIT 1',
            (case_id, source_system, external_id)).fetchone())


def update_document(did, **kw):
    if not kw:
        return
    fields, vals = [], []
    for k, v in kw.items():
        fields.append(f'{k}=?')
        vals.append(v)
    vals.append(did)
    with _conn() as c:
        c.execute(f'UPDATE case_documents SET {",".join(fields)} WHERE id=?', vals)


def delete_document(did):
    with _conn() as c:
        c.execute('DELETE FROM case_documents WHERE id=?', (did,))


def create_run(case_id, mode='standard'):
    rid = 'run-' + uuid.uuid4().hex[:10]
    stages = [
        {'key': 'ingest', 'name': '病例解析', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'structure', 'name': '结构化抽取', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'deident', 'name': '脱敏处理', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'rules', 'name': '形式质控', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'insurance', 'name': '医保用药核查', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'sigcheck', 'name': '签名图像核验', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'semantic', 'name': '内涵质控', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'score', 'name': '评分定级', 'status': 'pending', 'message': '', 'seconds': None},
        {'key': 'report', 'name': '报告生成', 'status': 'pending', 'message': '', 'seconds': None},
    ]
    with _conn() as c:
        c.execute('INSERT INTO runs(id,case_id,status,stage,progress,mode,started_at,stages,result)'
                  ' VALUES(?,?,?,?,?,?,?,?,?)',
                  (rid, case_id, 'running', 'ingest', 0, mode, _now(),
                   json.dumps(stages, ensure_ascii=False), '{}'))
    return rid


def update_run(rid, **kw):
    fields, vals = [], []
    for k, v in kw.items():
        if k in ('stages', 'result'):
            v = json.dumps(v, ensure_ascii=False)
        fields.append(f'{k}=?')
        vals.append(v)
    vals.append(rid)
    with _conn() as c:
        c.execute(f'UPDATE runs SET {",".join(fields)} WHERE id=?', vals)


def get_run(rid):
    with _conn() as c:
        return _run(c.execute('SELECT * FROM runs WHERE id=?', (rid,)).fetchone())


def latest_run(case_id, status=None):
    sql = 'SELECT * FROM runs WHERE case_id=?'
    args = [case_id]
    if status:
        sql += ' AND status=?'
        args.append(status)
    sql += ' ORDER BY started_at DESC LIMIT 1'
    with _conn() as c:
        return _run(c.execute(sql, args).fetchone())


def save_findings(run_id, case_id, findings):
    with _conn() as c:
        c.execute('DELETE FROM findings WHERE run_id=?', (run_id,))
        for i, f in enumerate(findings):
            c.execute('''INSERT INTO findings(id,run_id,case_id,rule_id,section,dimension,title,severity,
                         deduction,grade_clause,page,doc,evidence,analysis,suggestion,source,confidence,
                         origin,sort_order,review_status,review_note,comparisons,veto)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      ('f-' + uuid.uuid4().hex[:12], run_id, case_id, f.get('rule_id', ''),
                       f.get('section', 'other'), f.get('dimension', ''), f.get('title', ''),
                       f.get('severity', '一般'), f.get('deduction', 0), f.get('grade_clause') or '',
                       f.get('page'), f.get('doc', ''), f.get('evidence', ''), f.get('analysis', ''),
                       f.get('suggestion', ''), f.get('source', ''), f.get('confidence', 1),
                       f.get('origin', 'rule'), i, 'pending', '',
                       json.dumps(f.get('comparisons') or [], ensure_ascii=False),
                       1 if f.get('veto') else 0))


def list_findings(run_id):
    with _conn() as c:
        rows = c.execute('SELECT * FROM findings WHERE run_id=? ORDER BY sort_order', (run_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d['comparisons'] = json.loads(d.get('comparisons') or '[]')
            except Exception:
                d['comparisons'] = []
            d['veto'] = bool(d.get('veto'))
            out.append(d)
        return out


def get_finding(fid):
    with _conn() as c:
        r = c.execute('SELECT * FROM findings WHERE id=?', (fid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d['comparisons'] = json.loads(d.get('comparisons') or '[]')
    except Exception:
        d['comparisons'] = []
    d['veto'] = bool(d.get('veto'))
    return d


def review_finding(fid, status, note='', user=None):
    user = user or {}
    with _conn() as c:
        c.execute('UPDATE findings SET review_status=?,review_note=?,reviewer=?,reviewed_at=? WHERE id=?',
                  (status, note, user.get('display_name') or user.get('username') or '', _now(), fid))
        r = c.execute('SELECT run_id FROM findings WHERE id=?', (fid,)).fetchone()
        rid = r['run_id'] if r else None
        c.execute('INSERT INTO finding_reviews(id,finding_id,run_id,action,note,user_id,username,created_at)'
                  ' VALUES(?,?,?,?,?,?,?,?)',
                  ('fr-' + uuid.uuid4().hex[:12], fid, rid, status, note,
                   user.get('id', ''), user.get('display_name') or user.get('username') or '', _now()))
        return rid


def review_stats(run_id):
    with _conn() as c:
        rows = c.execute('SELECT review_status, COUNT(*) n FROM findings WHERE run_id=? GROUP BY review_status',
                         (run_id,)).fetchall()
        return {r['review_status']: r['n'] for r in rows}


# ---------------- 规则候选（双向沉淀） ----------------
MAX_CANDIDATE_SAMPLES = 20


def _candidate(row):
    d = dict(row)
    try:
        d['samples'] = json.loads(d.get('samples') or '[]')
    except Exception:
        d['samples'] = []
    return d


def upsert_rule_candidate(fingerprint, title, section, dimension, source, origin_rule_id, sample):
    """同一 fingerprint 累加次数并追加证据样本；已决策的候选不因再次出现而改状态。"""
    now = _now()
    with _conn() as c:
        row = c.execute('SELECT * FROM rule_candidates WHERE fingerprint=?', (fingerprint,)).fetchone()
        if row:
            samples = (_candidate(row)['samples'] + [sample])[-MAX_CANDIDATE_SAMPLES:]
            c.execute('UPDATE rule_candidates SET occurrences=occurrences+1, samples=?, updated_at=?'
                      ' WHERE id=?',
                      (json.dumps(samples, ensure_ascii=False), now, row['id']))
            return _candidate(c.execute('SELECT * FROM rule_candidates WHERE id=?',
                                        (row['id'],)).fetchone())
        cid = 'rc-' + uuid.uuid4().hex[:12]
        c.execute('''INSERT INTO rule_candidates(id,fingerprint,title,section,dimension,source,
                     origin_rule_id,occurrences,samples,status,note,decided_by,decided_at,
                     created_at,updated_at) VALUES(?,?,?,?,?,?,?,1,?,'pending','','','',?,?)''',
                  (cid, fingerprint, title, section, dimension, source, origin_rule_id,
                   json.dumps([sample], ensure_ascii=False), now, now))
        return _candidate(c.execute('SELECT * FROM rule_candidates WHERE id=?', (cid,)).fetchone())


def get_rule_candidate(cid):
    with _conn() as c:
        row = c.execute('SELECT * FROM rule_candidates WHERE id=?', (cid,)).fetchone()
    return _candidate(row) if row else None


def list_rule_candidates(status='', limit=50):
    sql = 'SELECT * FROM rule_candidates'
    args = []
    if status:
        sql += ' WHERE status=?'
        args.append(status)
    sql += ' ORDER BY occurrences DESC, updated_at DESC LIMIT ?'
    args.append(int(limit))
    with _conn() as c:
        return [_candidate(r) for r in c.execute(sql, args).fetchall()]


def rule_candidate_counts():
    with _conn() as c:
        rows = c.execute('SELECT status, COUNT(*) n, SUM(occurrences) occ FROM rule_candidates'
                         ' GROUP BY status').fetchall()
    return {r['status']: {'candidates': r['n'], 'occurrences': r['occ'] or 0} for r in rows}


def decide_rule_candidate(cid, action, note='', user=None):
    status = {'accept': 'accepted', 'reject': 'rejected'}.get(action)
    if not status:
        return None
    user = user or {}
    with _conn() as c:
        cur = c.execute('UPDATE rule_candidates SET status=?, note=?, decided_by=?, decided_at=?,'
                        ' updated_at=? WHERE id=?',
                        (status, note, user.get('display_name') or user.get('username') or '',
                         _now(), _now(), cid))
        if not cur.rowcount:
            return None
        return _candidate(c.execute('SELECT * FROM rule_candidates WHERE id=?', (cid,)).fetchone())


# ---------------- 用户与审计 ----------------
def create_user(username, password_hash, display_name='', role='qc', dept='', must_change=0):
    uid = 'u-' + uuid.uuid4().hex[:10]
    with _conn() as c:
        c.execute('INSERT INTO users(id,username,password_hash,display_name,role,dept,status,must_change,created_at)'
                  ' VALUES(?,?,?,?,?,?,?,?,?)',
                  (uid, username, password_hash, display_name or username, role, dept, 'active',
                   must_change, _now()))
    return get_user(uid)


def get_user(uid):
    with _conn() as c:
        row = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        return dict(row) if row else None


def get_user_by_name(username):
    with _conn() as c:
        row = c.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        return dict(row) if row else None


def list_users():
    with _conn() as c:
        return [dict(r) for r in c.execute(
            'SELECT id,username,display_name,role,dept,status,must_change,created_at,last_login_at'
            ' FROM users ORDER BY created_at').fetchall()]


def update_user(uid, **kw):
    if not kw:
        return
    fields, vals = [], []
    for k, v in kw.items():
        fields.append(f'{k}=?')
        vals.append(v)
    vals.append(uid)
    with _conn() as c:
        c.execute(f'UPDATE users SET {",".join(fields)} WHERE id=?', vals)


def touch_login(uid):
    with _conn() as c:
        c.execute('UPDATE users SET last_login_at=? WHERE id=?',
                  (_now(), uid))


def add_audit(user, action, target_type='', target_id='', detail='', ip=''):
    user = user or {}
    with _conn() as c:
        c.execute('INSERT INTO audit_logs(id,user_id,username,action,target_type,target_id,detail,ip,created_at)'
                  ' VALUES(?,?,?,?,?,?,?,?,?)',
                  ('a-' + uuid.uuid4().hex[:12], user.get('id', ''),
                   user.get('display_name') or user.get('username') or '匿名',
                   action, target_type, target_id, detail, ip, _now()))


def list_audit(limit=200, action=''):
    sql = 'SELECT * FROM audit_logs'
    args = []
    if action:
        sql += ' WHERE action=?'
        args.append(action)
    sql += ' ORDER BY created_at DESC LIMIT ?'
    args.append(limit)
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


# ---------------- 结果版本与报告 ----------------
def add_result_version(run_id, version, result, findings, note='', user=None):
    user = user or {}
    snapshot = {'result': result, 'findings': findings}
    with _conn() as c:
        c.execute('INSERT INTO result_versions(id,run_id,version,score,grade,veto_count,snapshot,note,'
                  'user_id,username,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                  ('v-' + uuid.uuid4().hex[:12], run_id, version, result.get('score'),
                   result.get('grade'), (result.get('veto') or {}).get('count', 0),
                   json.dumps(snapshot, ensure_ascii=False), note,
                   user.get('id', ''), user.get('display_name') or user.get('username') or '系统', _now()))


def list_result_versions(run_id):
    with _conn() as c:
        rows = c.execute('SELECT id,run_id,version,score,grade,veto_count,note,username,created_at'
                         ' FROM result_versions WHERE run_id=? ORDER BY version', (run_id,)).fetchall()
        return [dict(r) for r in rows]


def get_result_version(run_id, version):
    with _conn() as c:
        row = c.execute('SELECT * FROM result_versions WHERE run_id=? AND version=?',
                        (run_id, version)).fetchone()
        if not row:
            return None
        d = dict(row)
        d['snapshot'] = json.loads(d.get('snapshot') or '{}')
        return d


def latest_version_no(run_id):
    with _conn() as c:
        row = c.execute('SELECT MAX(version) n FROM result_versions WHERE run_id=?', (run_id,)).fetchone()
        return row['n'] or 0


def set_report(run_id, version, html_path, docx_path=None):
    with _conn() as c:
        c.execute('INSERT INTO reports(id,run_id,version,html_path,docx_path,created_at)'
                  ' VALUES(?,?,?,?,?,?) ON CONFLICT(run_id,version) DO UPDATE SET'
                  ' html_path=excluded.html_path, docx_path=COALESCE(excluded.docx_path,reports.docx_path)',
                  ('r-' + uuid.uuid4().hex[:12], run_id, version, html_path, docx_path, _now()))


def get_report(run_id, version=None):
    with _conn() as c:
        if version:
            row = c.execute('SELECT * FROM reports WHERE run_id=? AND version=?', (run_id, version)).fetchone()
        else:
            row = c.execute('SELECT * FROM reports WHERE run_id=? ORDER BY version DESC LIMIT 1',
                            (run_id,)).fetchone()
        return dict(row) if row else None


# ---------------- 批量质控 ----------------
def create_batch(name, case_ids, mode='standard', created_by=''):
    bid = 'b-' + uuid.uuid4().hex[:10]
    with _conn() as c:
        c.execute('INSERT INTO batches(id,name,status,total,done,failed,case_ids,mode,created_by,created_at)'
                  ' VALUES(?,?,?,?,?,?,?,?,?,?)',
                  (bid, name, 'running', len(case_ids), 0, 0,
                   json.dumps(case_ids), mode, created_by, _now()))
    return bid


def update_batch(bid, **kw):
    if not kw:
        return
    fields, vals = [], []
    for k, v in kw.items():
        fields.append(f'{k}=?')
        vals.append(v)
    vals.append(bid)
    with _conn() as c:
        c.execute(f'UPDATE batches SET {",".join(fields)} WHERE id=?', vals)


def _batch(row):
    if not row:
        return None
    d = dict(row)
    try:
        d['case_ids'] = json.loads(d.get('case_ids') or '[]')
    except Exception:
        d['case_ids'] = []
    return d


def get_batch(bid):
    with _conn() as c:
        return _batch(c.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone())


def list_batches(limit=20):
    with _conn() as c:
        rows = c.execute('SELECT * FROM batches ORDER BY created_at DESC LIMIT ?', (limit,)).fetchall()
        return [_batch(r) for r in rows]


# ---------------- 合同审核 ----------------
def _contract_review(row):
    if not row:
        return None
    d = dict(row)
    d['result'] = json.loads(d.get('result') or '{}')
    return d


def create_contract_review(filename, file_path, text_path, size, sha256, contract_type='',
                           created_by='', owner_id='', rid=None, mode='rules'):
    rid = rid or ('contract-' + uuid.uuid4().hex[:10])
    now = _now()
    token = uuid.uuid4().hex
    with _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        try:
            c.execute('INSERT INTO contract_reviews(id,filename,file_path,text_path,size,sha256,contract_type,'
                      'status,progress,result,created_by,owner_id,created_at,updated_at,run_token,mode)'
                      ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (rid, filename, file_path, text_path, size, sha256, contract_type, 'pending', 0,
                       '{}', created_by, owner_id, now, now, token, mode))
        except sqlite3.IntegrityError:
            duplicate = c.execute('SELECT * FROM contract_reviews WHERE sha256=?', (sha256,)).fetchone()
            return _contract_review(duplicate), True
    return get_contract_review(rid), False


def get_contract_review(rid):
    with _conn() as c:
        return _contract_review(c.execute('SELECT * FROM contract_reviews WHERE id=?', (rid,)).fetchone())


def find_contract_review_by_hash(sha256):
    if not sha256:
        return None
    with _conn() as c:
        return _contract_review(c.execute('SELECT * FROM contract_reviews WHERE sha256=?',
                                          (sha256,)).fetchone())


def list_contract_reviews(limit=100, owner_id=None, is_admin=False):
    sql = 'SELECT * FROM contract_reviews WHERE 1=1'
    args = []
    if not is_admin:
        sql += ' AND owner_id=?'
        args.append(owner_id or '')
    sql += ' ORDER BY created_at DESC LIMIT ?'
    args.append(max(1, min(limit, 500)))
    with _conn() as c:
        rows = c.execute(sql, args).fetchall()
        out = []
        for row in rows:
            d = _contract_review(row)
            result = d.get('result') or {}
            d['risk_level'] = result.get('risk_level')
            d['completion_score'] = result.get('completion_score')
            d['finding_count'] = result.get('counts', {}).get('total', 0)
            out.append(d)
        return out


def update_contract_review(rid, run_token=None, **kw):
    if not kw:
        return
    fields, vals = [], []
    for key, value in kw.items():
        if key == 'result':
            value = json.dumps(value, ensure_ascii=False)
        fields.append(f'{key}=?')
        vals.append(value)
    vals.extend([_now(), rid])
    sql = f'UPDATE contract_reviews SET {",".join(fields)},updated_at=? WHERE id=?'
    if run_token is not None:
        sql += ' AND run_token=?'
        vals.append(run_token)
    with _conn() as c:
        c.execute(sql, vals)


def start_contract_review(rid, initial_token=None):
    token = uuid.uuid4().hex
    with _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        if initial_token is None:
            cursor = c.execute(
                "UPDATE contract_reviews SET status='running',progress=0,error='',run_token=?,updated_at=? "
                "WHERE id=? AND status IN ('done','failed')", (token, _now(), rid))
        else:
            cursor = c.execute(
                "UPDATE contract_reviews SET status='running',progress=0,error='',run_token=?,updated_at=? "
                "WHERE id=? AND status IN ('pending','running') AND run_token=?",
                (token, _now(), rid, initial_token))
        return token if cursor.rowcount else None


def delete_contract_review(rid):
    with _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute("UPDATE contract_reviews SET status='deleted',updated_at=? WHERE id=?", (_now(), rid))
        c.execute('DELETE FROM contract_findings WHERE review_id=?', (rid,))
        c.execute('DELETE FROM contract_review_versions WHERE review_id=?', (rid,))
        c.execute('DELETE FROM contract_reviews WHERE id=?', (rid,))


def _contract_finding(row):
    if not row:
        return None
    d = dict(row)
    d['needs_human_review'] = bool(d.get('needs_human_review'))
    return d


def _insert_contract_findings(c, review_id, findings):
    c.execute('DELETE FROM contract_findings WHERE review_id=?', (review_id,))
    for order, item in enumerate(findings):
        c.execute('INSERT INTO contract_findings(id,review_id,rule_id,title,category,severity,status,'
                  'evidence,explanation,suggestion,confidence,needs_human_review,review_status,'
                  'review_note,reviewer,reviewed_at,sort_order)'
                  ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  ('cf-' + uuid.uuid4().hex[:12], review_id, item.get('rule_id', ''),
                   item.get('title', ''), item.get('category', ''), item.get('severity', 'low'),
                   item.get('status', 'issue'), item.get('evidence', ''), item.get('explanation', ''),
                   item.get('suggestion', ''), item.get('confidence', 1),
                   1 if item.get('needs_human_review', True) else 0,
                   item.get('review_status', 'pending'), item.get('review_note', ''),
                   item.get('reviewer', ''), item.get('reviewed_at', ''), order))


def save_contract_findings(review_id, findings):
    with _conn() as c:
        _insert_contract_findings(c, review_id, findings)


def list_contract_findings(review_id):
    with _conn() as c:
        return [_contract_finding(r) for r in c.execute(
            'SELECT * FROM contract_findings WHERE review_id=? ORDER BY sort_order, id', (review_id,)).fetchall()]


def _insert_contract_review_version(c, review_id, version, result, findings, note='', user=None):
    user = user or {}
    snapshot = {'result': result, 'findings': findings}
    c.execute('INSERT INTO contract_review_versions(id,review_id,version,result,snapshot,note,'
              'user_id,username,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
              ('cv-' + uuid.uuid4().hex[:12], review_id, version,
               json.dumps(result, ensure_ascii=False), json.dumps(snapshot, ensure_ascii=False),
               note, user.get('id', ''), user.get('display_name') or user.get('username') or '系统', _now()))


def complete_contract_review(rid, run_token, result, findings):
    with _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute("SELECT id FROM contract_reviews WHERE id=? AND run_token=? AND status='running'",
                        (rid, run_token)).fetchone()
        if not row:
            return None
        version = c.execute('SELECT COALESCE(MAX(version),0)+1 FROM contract_review_versions WHERE review_id=?',
                            (rid,)).fetchone()[0]
        result = dict(result)
        result['version'] = version
        _insert_contract_findings(c, rid, findings)
        c.execute("UPDATE contract_reviews SET status='done',progress=1,result=?,error='',finished_at=?,updated_at=? "
                  "WHERE id=? AND run_token=?",
                  (json.dumps(result, ensure_ascii=False), _now(), _now(), rid, run_token))
        _insert_contract_review_version(c, rid, version, result, findings, '系统辅助审核')
        return version


def fail_contract_review(rid, run_token, error):
    with _conn() as c:
        c.execute("UPDATE contract_reviews SET status='failed',error=?,finished_at=?,updated_at=? "
                  "WHERE id=? AND run_token=? AND status='running'",
                  (error[:500], _now(), _now(), rid, run_token))


def review_contract_finding(rid, fid, status, note='', user=None):
    user = user or {}
    with _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        review = c.execute("SELECT * FROM contract_reviews WHERE id=? AND status='done'", (rid,)).fetchone()
        finding = c.execute('SELECT id FROM contract_findings WHERE id=? AND review_id=?',
                            (fid, rid)).fetchone()
        if not review or not finding:
            return None
        c.execute('UPDATE contract_findings SET review_status=?,review_note=?,reviewer=?,reviewed_at=? WHERE id=?',
                  (status, note, user.get('display_name') or user.get('username') or '', _now(), fid))
        findings = [_contract_finding(r) for r in c.execute(
            'SELECT * FROM contract_findings WHERE review_id=? ORDER BY sort_order,id', (rid,)).fetchall()]
        active = [item for item in findings if item.get('review_status') != 'rejected']
        rejected_rules = {item.get('rule_id') for item in findings
                          if item.get('review_status') == 'rejected'}
        result = json.loads(review['result'] or '{}')
        counts = {level: len([item for item in active if item.get('severity') == level])
                  for level in ('high', 'medium', 'low')}
        result['counts'] = {'total': len(active), **counts}
        result['findings'] = active
        checklist = result.get('checklist') or []
        required = [item for item in checklist if item.get('required')]
        if required:
            passed = len([item for item in required
                          if item.get('status') == 'pass' or item.get('rule_id') in rejected_rules])
            result['completion_score'] = round(passed / len(required) * 100)
        result['risk_level'] = '重点关注' if counts['high'] else ('一般复核' if counts['medium'] else '常规复核')
        result['summary'] = (f'复核后保留{len(active)}项需关注内容，其中高风险{counts["high"]}项、'
                             f'中风险{counts["medium"]}项；必备要素完整度{result.get("completion_score")}%。'
                             '该结果仅为辅助审核意见，须由法务或授权人员复核。')
        result['review_stats'] = {state: len([item for item in findings if item.get('review_status') == state])
                                  for state in ('pending', 'confirmed', 'rejected')}
        version = c.execute('SELECT COALESCE(MAX(version),0)+1 FROM contract_review_versions WHERE review_id=?',
                            (rid,)).fetchone()[0]
        result['version'] = version
        c.execute('UPDATE contract_reviews SET result=?,updated_at=? WHERE id=?',
                  (json.dumps(result, ensure_ascii=False), _now(), rid))
        _insert_contract_review_version(c, rid, version, result, active,
                                        f'人工复核：{status}' + (f'；{note}' if note else ''), user)
        return {'version': version, 'counts': result['counts'], 'review_stats': result['review_stats']}


def add_contract_review_version(review_id, version, result, findings, note='', user=None):
    with _conn() as c:
        _insert_contract_review_version(c, review_id, version, result, findings, note, user)


def list_contract_review_versions(review_id):
    with _conn() as c:
        return [dict(r) for r in c.execute(
            'SELECT id,review_id,version,note,username,created_at FROM contract_review_versions'
            ' WHERE review_id=? ORDER BY version', (review_id,)).fetchall()]


def get_contract_review_version(review_id, version):
    with _conn() as c:
        row = c.execute('SELECT * FROM contract_review_versions WHERE review_id=? AND version=?',
                        (review_id, version)).fetchone()
        if not row:
            return None
        d = dict(row)
        d['result'] = json.loads(d.get('result') or '{}')
        d['snapshot'] = json.loads(d.get('snapshot') or '{}')
        return d


# ---------------- 知识库 ----------------
def add_knowledge_document(domain, title, content, source='', version='1.0', status='active',
                           tags='', supersedes_id='', created_by=''):
    did = 'kb-' + uuid.uuid4().hex[:12]
    now = _now()
    digest = hashlib.sha256((content or '').encode('utf-8')).hexdigest()
    with _conn() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM knowledge_documents WHERE domain=? AND title=? AND version=?',
                     (domain, title, version)).fetchone():
            raise ValueError('该知识主题的版本已存在，请递增版本号')
        current = c.execute('SELECT * FROM knowledge_documents WHERE domain=? AND title=? AND is_current=1',
                            (domain, title)).fetchone()
        if supersedes_id:
            previous = c.execute('SELECT * FROM knowledge_documents WHERE id=?',
                                 (supersedes_id,)).fetchone()
            if not previous or previous['domain'] != domain or previous['title'] != title:
                raise ValueError('新版本必须与上一版本属于同一知识主题')
            if not previous['is_current']:
                raise ValueError('只能替代当前知识版本')
        elif current:
            raise ValueError('同一知识主题已存在当前版本，请通过 supersedes_id 替代')
        if current:
            c.execute('UPDATE knowledge_documents SET is_current=0,updated_at=? WHERE id=?',
                      (now, current['id']))
        try:
            c.execute('INSERT INTO knowledge_documents(id,domain,title,source,version,status,content,tags,'
                      'sha256,is_current,supersedes_id,created_by,created_at,updated_at)'
                      ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (did, domain, title, source, version, status, content, tags,
                       digest, 1, supersedes_id or '', created_by, now, now))
        except sqlite3.IntegrityError as exc:
            raise ValueError('知识版本或当前版本已存在') from exc
    return get_knowledge_document(did)


def get_knowledge_document(did):
    with _conn() as c:
        row = c.execute('SELECT * FROM knowledge_documents WHERE id=?', (did,)).fetchone()
        return dict(row) if row else None


def find_knowledge_document(domain, title, version):
    with _conn() as c:
        row = c.execute('SELECT * FROM knowledge_documents WHERE domain=? AND title=? AND version=? LIMIT 1',
                        (domain, title, version)).fetchone()
        return dict(row) if row else None


def current_knowledge_document(domain, title):
    with _conn() as c:
        row = c.execute('SELECT * FROM knowledge_documents WHERE domain=? AND title=? AND is_current=1',
                        (domain, title)).fetchone()
        return dict(row) if row else None


def list_knowledge_documents(domain='', query='', include_history=False, limit=200):
    sql = 'SELECT * FROM knowledge_documents WHERE 1=1'
    args = []
    if domain:
        sql += ' AND domain=?'
        args.append(domain)
    if not include_history:
        sql += ' AND is_current=1'
    if query:
        sql += ' AND (title LIKE ? OR source LIKE ? OR tags LIKE ? OR content LIKE ?)'
        like = f'%{query}%'
        args.extend([like, like, like, like])
    sql += ' ORDER BY domain, title, created_at DESC LIMIT ?'
    args.append(max(1, min(limit, 500)))
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def update_knowledge_status(did, status):
    if status not in ('active', 'draft', 'archived'):
        raise ValueError('知识状态仅支持 active/draft/archived')
    with _conn() as c:
        c.execute('UPDATE knowledge_documents SET status=?,updated_at=? WHERE id=?', (status, _now(), did))
    return get_knowledge_document(did)


# ---------------- 规则草稿（制定 → 确认生效） ----------------
def _draft(row):
    d = dict(row)
    try:
        d['payload'] = json.loads(d.get('payload') or '{}')
    except Exception:
        d['payload'] = {}
    return d


def create_rule_draft(domain, kind, title, payload, user=None):
    user = user or {}
    now = _now()
    did = 'rd-' + uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute('INSERT INTO rule_drafts(id,domain,kind,title,payload,status,note,created_by,'
                  'created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                  (did, domain, kind, title, json.dumps(payload, ensure_ascii=False), 'draft', '',
                   user.get('display_name') or user.get('username') or '', now, now))
        return _draft(c.execute('SELECT * FROM rule_drafts WHERE id=?', (did,)).fetchone())


def get_rule_draft(did):
    with _conn() as c:
        row = c.execute('SELECT * FROM rule_drafts WHERE id=?', (did,)).fetchone()
    return _draft(row) if row else None


def list_rule_drafts(domain='', status='', limit=100):
    sql = 'SELECT * FROM rule_drafts WHERE 1=1'
    args = []
    if domain:
        sql += ' AND domain=?'
        args.append(domain)
    if status:
        sql += ' AND status=?'
        args.append(status)
    sql += ' ORDER BY updated_at DESC LIMIT ?'
    args.append(max(1, min(int(limit), 500)))
    with _conn() as c:
        return [_draft(r) for r in c.execute(sql, args).fetchall()]


def rule_draft_counts(domain=''):
    sql = 'SELECT domain, status, COUNT(*) n FROM rule_drafts'
    args = []
    if domain:
        sql += ' WHERE domain=?'
        args.append(domain)
    sql += ' GROUP BY domain, status'
    with _conn() as c:
        rows = c.execute(sql, args).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r['domain'], {})[r['status']] = r['n']
    return out


def update_rule_draft(did, title, payload):
    with _conn() as c:
        cur = c.execute('UPDATE rule_drafts SET title=?, payload=?, updated_at=? WHERE id=?',
                        (title, json.dumps(payload, ensure_ascii=False), _now(), did))
        if not cur.rowcount:
            return None
        return _draft(c.execute('SELECT * FROM rule_drafts WHERE id=?', (did,)).fetchone())


def decide_rule_draft(did, status, note='', user=None, applied_id='', backup='', applied_at=''):
    user = user or {}
    now = _now()
    with _conn() as c:
        cur = c.execute('UPDATE rule_drafts SET status=?, note=?, decided_by=?, decided_at=?,'
                        ' updated_at=?, applied_id=?, backup=?, applied_at=? WHERE id=?',
                        (status, note, user.get('display_name') or user.get('username') or '',
                         now, now, applied_id, backup, applied_at, did))
        if not cur.rowcount:
            return None
        return _draft(c.execute('SELECT * FROM rule_drafts WHERE id=?', (did,)).fetchone())


def delete_rule_draft(did):
    with _conn() as c:
        cur = c.execute('DELETE FROM rule_drafts WHERE id=?', (did,))
        return bool(cur.rowcount)
