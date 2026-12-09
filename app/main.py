"""医案智控 MRQC · FastAPI 服务。"""
import glob, hashlib, json, os, platform as host_platform, shutil, sys, threading, uuid, datetime, zipfile
from typing import List
from fastapi import FastAPI, UploadFile, File, HTTPException, Request, Response, Form
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (config, db, ingest, pipeline, scoring, report, segment, extract, llm, ruledocs,
               auth, inscatalog, platform, contracts, knowledge, rulereg, rule_candidates,
               rule_drafts)

app = FastAPI(title='医案智控 MRQC', version='1.4.0')
app.mount('/static', StaticFiles(directory=config.STATIC_DIR), name='static')

PUBLIC_API = ('/api/health', '/api/auth/login')
ANONYMOUS_USER = {'id': '', 'username': 'admin', 'display_name': '系统管理员', 'role': 'admin'}


def _public_run(run):
    """剥离服务端内部字段（绝对路径等），避免通过接口外泄。"""
    if not run:
        return run
    if isinstance(run.get('result'), dict):
        run = dict(run)
        run['result'] = dict(run['result'])
        run['result'].pop('report_file', None)
    return run


@app.middleware('http')
async def auth_gate(request: Request, call_next):
    path = request.url.path
    if path.startswith('/api/'):
        if not config.AUTH_ENABLED:
            # 免登录模式：以内置管理员身份直接放行
            request.state.user = dict(ANONYMOUS_USER)
        elif path not in PUBLIC_API:
            user = auth.user_from_request(request)
            if not user:
                return JSONResponse({'detail': '未登录或会话已过期'}, status_code=401)
            request.state.user = user
    response = await call_next(request)
    if path.startswith('/static/'):
        # 静态资源每次重新校验，避免升级后浏览器继续使用旧界面
        response.headers['Cache-Control'] = 'no-cache'
    return response


def _user(request):
    return getattr(request.state, 'user', None)


def _require(request, roles=('admin',)):
    u = _user(request)
    if not u or u.get('role') not in roles:
        raise HTTPException(403, '当前账号无权限执行该操作')
    return u


@app.on_event('startup')
def _startup():
    db.init_db()
    auth.ensure_admin()
    knowledge.ensure_seed_documents()
    ensure_demo()


def ensure_demo():
    for c in db.list_cases():
        if c.get('meta', {}).get('demo'):
            return c['id']
    # 便携包/医院部署不带演示 OCR 文本时，跳过演示病例，由用户接入真实病历
    if not glob.glob(os.path.join(config.LEGACY_OCR_DIR, 'page_*.txt')):
        return None
    cid = db.create_case(
        patient_name='演示患者', record_no='000000', dept='老年医学科(干部保健科)',
        source='demo', intake_status='ready',
        meta={'demo': True, 'title': '演示病例 · 168页扫描件',
              'note': '示范医院真实住院病历（已脱敏OCR）'})
    case_dir = os.path.join(config.CASES_DIR, cid)
    try:
        n = ingest.import_legacy_ocr(config.LEGACY_OCR_DIR, case_dir)
    except FileNotFoundError:
        db.delete_case(cid)
        shutil.rmtree(case_dir, ignore_errors=True)
        return None
    db.update_case(cid, page_count=n, status='ready')
    return cid


class RunReq(BaseModel):
    mode: str = 'standard'


class IntakeReq(BaseModel):
    visit_no: str = ''
    visit_type: str = 'inpatient'
    patient_name: str = ''
    dept: str = ''
    admission_date: str = ''
    discharge_date: str = ''


class SubmitReq(BaseModel):
    mode: str = 'standard'
    force: bool = False


class ReviewReq(BaseModel):
    status: str
    note: str = ''


class CandidateDecisionReq(BaseModel):
    action: str
    note: str = ''


class SettingsReq(BaseModel):
    base_url: str = ''
    model: str = ''
    api_key: str = ''
    timeout: int = 150
    retries: int = 3
    temperature: float = 0
    clear_key: bool = False


class SettingsTestReq(BaseModel):
    base_url: str = ''
    model: str = ''
    api_key: str = ''
    timeout: int = 0


class RuleDocReq(BaseModel):
    name: str
    content: str


class ContractReviewReq(BaseModel):
    status: str
    note: str = ''


class ContractRerunReq(BaseModel):
    mode: str = ''


class KnowledgeDocReq(BaseModel):
    domain: str
    title: str
    content: str
    source: str = ''
    version: str = '1.0'
    status: str = 'active'
    tags: str = ''
    supersedes_id: str = ''


class KnowledgeStatusReq(BaseModel):
    status: str


class RuleDraftReq(BaseModel):
    domain: str
    kind: str = 'new'
    title: str = ''
    payload: dict


class RuleDraftPatch(BaseModel):
    title: str = ''
    payload: dict


class RuleDraftDecision(BaseModel):
    action: str
    note: str = ''


class RuleSetRestoreReq(BaseModel):
    backup: str


class LoginReq(BaseModel):
    username: str
    password: str


class PasswordReq(BaseModel):
    old_password: str
    new_password: str


class UserReq(BaseModel):
    username: str = ''
    password: str = ''
    display_name: str = ''
    role: str = 'qc'
    dept: str = ''


class UserPatchReq(BaseModel):
    display_name: str = ''
    role: str = ''
    dept: str = ''
    status: str = ''
    password: str = ''


@app.get('/', response_class=HTMLResponse)
def index():
    p = os.path.join(config.STATIC_DIR, 'index.html')
    if not os.path.exists(p):
        return HTMLResponse('<h1>前端未安装</h1>', status_code=500)
    return FileResponse(p)


@app.get('/workbench', response_class=HTMLResponse)
def workbench():
    p = os.path.join(config.STATIC_DIR, 'workbench.html')
    if not os.path.exists(p):
        return HTMLResponse('<h1>医疗智能体工作台未安装</h1>', status_code=500)
    return FileResponse(p)


@app.get('/contracts', response_class=HTMLResponse)
def contracts_workbench():
    p = os.path.join(config.STATIC_DIR, 'contracts.html')
    if not os.path.exists(p):
        return HTMLResponse('<h1>合同审核工作台未安装</h1>', status_code=500)
    return FileResponse(p)


@app.get('/api/health')
def health():
    return {'ok': True, 'llm_enabled': config.LLM_ENABLED}


@app.post('/api/auth/login')
def login(req: LoginReq):
    u = db.get_user_by_name((req.username or '').strip())
    if not u or u.get('status') != 'active' or not auth.verify_password(req.password, u.get('password_hash') or ''):
        db.add_audit(None, 'login_failed', 'user', '', f'用户名 {req.username}')
        raise HTTPException(401, '用户名或密码错误')
    db.touch_login(u['id'])
    db.add_audit(u, 'login', 'user', u['id'], '登录系统')
    resp = JSONResponse({'ok': True, 'user': auth.public_user(db.get_user(u['id']))})
    resp.set_cookie(auth.COOKIE_NAME, auth.make_token(u['id']),
                    max_age=config.SESSION_HOURS * 3600, httponly=True, samesite='lax')
    return resp


@app.post('/api/auth/logout')
def logout(request: Request):
    u = _user(request)
    if u:
        db.add_audit(u, 'logout', 'user', u['id'], '退出登录')
    resp = JSONResponse({'ok': True})
    resp.delete_cookie(auth.COOKIE_NAME)
    return resp


@app.get('/api/auth/me')
def me(request: Request):
    return {'user': auth.public_user(_user(request)), 'auth_enabled': config.AUTH_ENABLED}


@app.post('/api/auth/password')
def change_password(req: PasswordReq, request: Request):
    u = _user(request)
    if not auth.verify_password(req.old_password, u.get('password_hash') or ''):
        raise HTTPException(400, '原密码不正确')
    if len(req.new_password or '') < 6:
        raise HTTPException(400, '新密码至少6位')
    db.update_user(u['id'], password_hash=auth.hash_password(req.new_password), must_change=0)
    db.add_audit(u, 'password', 'user', u['id'], '修改本人密码')
    return {'ok': True}


@app.get('/api/users')
def list_users(request: Request):
    _require(request, ('admin',))
    return {'users': db.list_users()}


@app.post('/api/users')
def create_user(req: UserReq, request: Request):
    admin = _require(request, ('admin',))
    username = (req.username or '').strip()
    if not username or len(req.password or '') < 6:
        raise HTTPException(400, '用户名必填，初始密码至少6位')
    if db.get_user_by_name(username):
        raise HTTPException(400, '用户名已存在')
    if req.role not in ('admin', 'qc', 'viewer'):
        raise HTTPException(400, '角色仅支持 admin/qc/viewer')
    u = db.create_user(username, auth.hash_password(req.password),
                       display_name=req.display_name or username,
                       role=req.role, dept=req.dept, must_change=1)
    db.add_audit(admin, 'user_create', 'user', u['id'], f"新增用户 {username}（{req.role}）")
    return {'ok': True, 'user': auth.public_user(u)}


@app.patch('/api/users/{uid}')
def update_user(uid: str, req: UserPatchReq, request: Request):
    admin = _require(request, ('admin',))
    u = db.get_user(uid)
    if not u:
        raise HTTPException(404, '用户不存在')
    if uid == admin['id'] and (req.status == 'disabled' or (req.role and req.role != 'admin')):
        raise HTTPException(400, '不能停用当前登录账号或降低其管理员角色')
    kw = {}
    if req.display_name:
        kw['display_name'] = req.display_name
    if req.role in ('admin', 'qc', 'viewer'):
        kw['role'] = req.role
    if req.dept:
        kw['dept'] = req.dept
    if req.status in ('active', 'disabled'):
        kw['status'] = req.status
    if req.password:
        if len(req.password) < 6:
            raise HTTPException(400, '密码至少6位')
        kw['password_hash'] = auth.hash_password(req.password)
        kw['must_change'] = 1
    db.update_user(uid, **kw)
    db.add_audit(admin, 'user_update', 'user', uid, json.dumps(req.dict(exclude_none=True), ensure_ascii=False))
    return {'ok': True}


@app.get('/api/audit')
def audit_logs(request: Request, limit: int = 100, action: str = ''):
    _require(request, ('admin',))
    return {'logs': db.list_audit(limit=max(1, min(limit, 500)), action=action)}


@app.get('/api/platform')
def platform_registry():
    return platform.registry()


@app.get('/api/system')
def system():
    return {'name': '医案智控 MRQC', 'version': '1.4.0',
            'llm_enabled': config.LLM_ENABLED, 'max_rounds': config.MAX_ROUNDS,
            'auth_enabled': config.AUTH_ENABLED,
            'standard': config.STANDARD['name'], 'standard_note': config.STANDARD['note'],
            'cases': len(db.list_cases()), 'time': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
            'rule_set_version': rulereg.version(),
            'rule_candidates': db.rule_candidate_counts(),
            'features': ['七阶段质控流水线', '院内2021版评分表', '单项否决', '三维质控评价',
                         '脱敏处理', '多证据对照', '原文定位', '人工复核重算', '结果版本化',
                         '审计日志', '用户与角色', '批量质控', '规则文档', 'HTML/Word报告',
                         '合同辅助审核', '合同风险证据定位', '合同复核版本化', '本地知识库']}


# ---------------- 合同辅助审核 ----------------
def _run_contract_review(rid, initial_token):
    token = db.start_contract_review(rid, initial_token)
    if not token:
        return
    review = db.get_contract_review(rid)
    if not review:
        return
    try:
        db.update_contract_review(rid, run_token=token, progress=0.15)
        with open(review['text_path'], encoding='utf-8', errors='ignore') as handle:
            text = handle.read()
        mode = review.get('mode') if review.get('mode') in CONTRACT_MODES else 'rules'
        result = contracts.review_contract(text, review.get('contract_type') or '')
        result['mode'] = mode
        if mode == 'hybrid':
            db.update_contract_review(rid, run_token=token, progress=0.55)
            extras, meta = contracts.model_review(text, result.get('findings') or [])
            result['model_review'] = meta
            if extras:
                result = contracts.merge_model_findings(result, extras, meta)
            if meta.get('status') != 'ok':
                result.setdefault('warnings', []).append(
                    f'模型复核未完成（{meta.get("error") or meta.get("status")}），已按规则结果出具。')
        else:
            result['model_review'] = {'status': 'not_requested', 'model': '', 'error': ''}
        baseline = db.current_knowledge_document('contract_review', '合同辅助审核基线规则')
        result['knowledge'] = ({'id': baseline['id'], 'title': baseline['title'],
                                'version': baseline['version'], 'source': baseline['source']}
                               if baseline else None)
        version = db.complete_contract_review(rid, token, result, result.get('findings') or [])
        if version is not None:
            db.add_audit(None, 'contract_review_done', 'contract_review', rid,
                         f"发现 {result.get('counts', {}).get('total', 0)} 项需关注内容")
    except Exception as exc:
        db.fail_contract_review(rid, token, str(exc))


def _can_access_contract(review, user):
    if not review:
        return False
    return user.get('role') == 'admin' or review.get('owner_id') == user.get('id', '')


def _accessible_contract(rid, user):
    review = db.get_contract_review(rid)
    if not _can_access_contract(review, user):
        raise HTTPException(404, '合同审核任务不存在')
    return review


_CONTRACT_INTERNAL_FIELDS = ('file_path', 'text_path', 'run_token', 'sha256', 'owner_id')


def _public_contract(review):
    review = dict(review or {})
    for key in _CONTRACT_INTERNAL_FIELDS:
        review.pop(key, None)
    return review


def _contract_detail(rid, user):
    review = _accessible_contract(rid, user)
    for key in _CONTRACT_INTERNAL_FIELDS:
        review.pop(key, None)
    review['findings'] = db.list_contract_findings(rid)
    review['versions'] = db.list_contract_review_versions(rid)
    return review


CONTRACT_MODES = ('rules', 'hybrid')


@app.post('/api/contract-reviews')
async def create_contract_review(request: Request, file: UploadFile = File(...),
                                 title: str = Form(''), contract_type: str = Form(''),
                                 mode: str = Form('rules')):
    user = _require(request, ('admin', 'qc'))
    mode = mode if mode in CONTRACT_MODES else 'rules'
    raw = await file.read(contracts.MAX_FILE_SIZE + 1)
    if not raw:
        raise HTTPException(400, '文件内容为空')
    if len(raw) > contracts.MAX_FILE_SIZE:
        raise HTTPException(400, '文件超过20MB限制')
    filename = os.path.basename(file.filename or '合同文件')
    try:
        text = contracts.extract_text(filename, raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not text:
        raise HTTPException(422, '未提取到合同正文；扫描件请先OCR或上传可复制文本的DOCX/PDF')
    sha = hashlib.sha256(raw).hexdigest()
    rid = 'contract-' + uuid.uuid4().hex[:10]
    storage = os.path.join(config.CONTRACTS_DIR, rid)
    suffix = os.path.splitext(filename)[1].lower()
    file_path = os.path.join(storage, 'source' + suffix)
    text_path = os.path.join(storage, 'text.txt')
    review, duplicate = db.create_contract_review(
        filename, file_path, text_path, len(raw), sha,
        contract_type=(contract_type or '').strip()[:40],
        created_by=user.get('display_name') or user.get('username') or '',
        owner_id=user.get('id', ''), rid=rid, mode=mode)
    if duplicate:
        if not _can_access_contract(review, user):
            raise HTTPException(409, '该合同已存在，但当前账号无权访问原审核记录')
        return JSONResponse({'review': _public_contract(review), 'duplicate': True}, status_code=200)
    try:
        os.makedirs(storage, exist_ok=True)
        with open(file_path, 'wb') as handle:
            handle.write(raw)
        with open(text_path, 'w', encoding='utf-8') as handle:
            handle.write(text)
        db.update_contract_review(rid, filename=(title or filename).strip()[:200])
    except Exception:
        db.delete_contract_review(rid)
        shutil.rmtree(storage, ignore_errors=True)
        raise
    db.add_audit(user, 'contract_upload', 'contract_review', rid,
                 f'上传合同 {filename}（{len(raw)} bytes）')
    threading.Thread(target=_run_contract_review, args=(rid, review['run_token']), daemon=True).start()
    return JSONResponse({'review': _public_contract(db.get_contract_review(rid)), 'duplicate': False},
                        status_code=202)


@app.get('/api/contract-reviews')
def list_contract_reviews(request: Request, limit: int = 100):
    user = _user(request) or dict(ANONYMOUS_USER)
    reviews = db.list_contract_reviews(
        limit, owner_id=user.get('id', ''), is_admin=user.get('role') == 'admin')
    return {'reviews': [_public_contract(item) for item in reviews]}


@app.get('/api/contract-reviews/{rid}')
def get_contract_review(rid: str, request: Request):
    return _contract_detail(rid, _user(request))


@app.post('/api/contract-reviews/{rid}/run')
def rerun_contract_review(rid: str, request: Request, req: ContractRerunReq = None):
    user = _require(request, ('admin', 'qc'))
    review = _accessible_contract(rid, user)
    if review.get('status') in ('running', 'pending'):
        return {'review_id': rid, 'already_running': True}
    mode = req.mode if req and req.mode in CONTRACT_MODES else ''
    if mode:
        db.update_contract_review(rid, mode=mode)
        review['mode'] = mode
    token = db.start_contract_review(rid)
    if not token:
        raise HTTPException(404, '合同审核任务不存在')
    threading.Thread(target=_run_contract_review, args=(rid, token), daemon=True).start()
    return JSONResponse({'review_id': rid, 'status': 'running'}, status_code=202)


@app.delete('/api/contract-reviews/{rid}')
def delete_contract_review(rid: str, request: Request):
    user = _require(request, ('admin', 'qc'))
    review = _accessible_contract(rid, user)
    db.delete_contract_review(rid)
    if review.get('file_path'):
        shutil.rmtree(os.path.dirname(review['file_path']), ignore_errors=True)
    db.add_audit(user, 'contract_delete', 'contract_review', rid, '删除合同审核任务')
    return {'ok': True}


@app.get('/api/contract-reviews/{rid}/source')
def contract_source(rid: str, request: Request):
    review = _accessible_contract(rid, _user(request))
    if not review.get('text_path') or not os.path.isfile(review['text_path']):
        raise HTTPException(404, '合同原文不存在')
    with open(review['text_path'], encoding='utf-8', errors='ignore') as handle:
        return {'review_id': rid, 'text': handle.read()}


@app.post('/api/contract-reviews/{rid}/findings/{fid}/review')
def review_contract_finding(rid: str, fid: str, req: ContractReviewReq, request: Request):
    user = _require(request, ('admin', 'qc'))
    review = _accessible_contract(rid, user)
    if req.status not in ('confirmed', 'rejected', 'pending'):
        raise HTTPException(400, 'status 仅支持 confirmed/rejected/pending')
    if review.get('status') != 'done':
        raise HTTPException(409, '合同审核完成后方可人工复核')
    result = db.review_contract_finding(rid, fid, req.status, req.note, user)
    if result is None:
        raise HTTPException(404, '合同缺陷不存在')
    db.add_audit(user, 'contract_review', 'contract_finding', fid,
                 f"复核为 {req.status}" + (f"：{req.note[:80]}" if req.note else ''))
    return {'ok': True, **result}


@app.get('/api/contract-reviews/{rid}/versions')
def contract_review_versions(rid: str, request: Request):
    _accessible_contract(rid, _user(request))
    return {'versions': db.list_contract_review_versions(rid)}


@app.get('/api/contract-reviews/{rid}/versions/{version}')
def contract_review_version(rid: str, version: int, request: Request):
    _accessible_contract(rid, _user(request))
    item = db.get_contract_review_version(rid, version)
    if not item:
        raise HTTPException(404, '合同审核版本不存在')
    return item


@app.get('/api/contract-reviews/{rid}/export')
def export_contract_review(rid: str, request: Request):
    review = _contract_detail(rid, _user(request))
    if review.get('status') != 'done':
        raise HTTPException(400, '合同审核尚未完成')
    return JSONResponse(review, headers={'Content-Disposition': f'attachment; filename="contract_review_{rid}.json"'})


# ---------------- 本地知识库 ----------------
@app.get('/api/knowledge-base/documents')
def list_knowledge_documents(domain: str = '', q: str = '', include_history: int = 0, limit: int = 100):
    return {'documents': knowledge.search_knowledge(q, domain, limit,
                                                    include_history=bool(include_history))}


@app.get('/api/knowledge-base/search')
def search_knowledge_documents(domain: str = '', q: str = '', limit: int = 50):
    return {'documents': knowledge.search_knowledge(q, domain, limit)}


@app.get('/api/knowledge-base/documents/{kid}')
def get_knowledge_document(kid: str):
    item = db.get_knowledge_document(kid)
    if not item:
        raise HTTPException(404, '知识文档不存在')
    return item


@app.post('/api/knowledge-base/documents')
def create_knowledge_document(req: KnowledgeDocReq, request: Request):
    user = _require(request, ('admin',))
    if req.domain not in ('record_qc', 'contract_review', 'shared'):
        raise HTTPException(400, 'domain 仅支持 record_qc/contract_review/shared')
    if not req.title.strip() or not req.content.strip():
        raise HTTPException(400, '知识标题和内容不能为空')
    if len(req.content.encode('utf-8')) > 1024 * 1024:
        raise HTTPException(400, '单条知识内容不能超过1MB')
    if req.status not in ('active', 'draft', 'archived'):
        raise HTTPException(400, 'status 仅支持 active/draft/archived')
    try:
        item = db.add_knowledge_document(
            req.domain, req.title.strip()[:200], req.content, source=req.source.strip()[:500],
            version=req.version.strip()[:50] or '1.0', status=req.status, tags=req.tags.strip()[:300],
            supersedes_id=req.supersedes_id.strip(), created_by=user.get('display_name') or user.get('username') or '')
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.add_audit(user, 'knowledge_create', 'knowledge_document', item['id'],
                 f"{req.domain} · {req.title} · {req.version}")
    return item


@app.patch('/api/knowledge-base/documents/{kid}/status')
def update_knowledge_document_status(kid: str, req: KnowledgeStatusReq, request: Request):
    user = _require(request, ('admin',))
    if not db.get_knowledge_document(kid):
        raise HTTPException(404, '知识文档不存在')
    try:
        item = db.update_knowledge_status(kid, req.status)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.add_audit(user, 'knowledge_status', 'knowledge_document', kid, f'状态更新为 {req.status}')
    return item


@app.get('/api/cases')
def list_cases():
    return {'cases': db.list_cases()}


@app.post('/api/cases/demo')
def make_demo(request: Request):
    cid = ensure_demo()
    if not cid:
        raise HTTPException(404, '当前安装未内置演示病例，请通过“接入病历”上传文件')
    db.add_audit(_user(request), 'demo', 'case', cid, '载入演示病例')
    return {'case_id': cid, 'case': db.get_case(cid)}


ALLOWED_DOC_EXT = ('.pdf', '.docx', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff', '.txt', '.md')
# 住院病案回收清单：基础项每份必有；条件项按实际诊疗发生判断
REQUIRED_DOCS = ('病案首页', '入院记录', '病程记录', '出院记录', '医嘱单', '知情同意')
CONDITIONAL_DOCS = {
    '手术记录': ('手术', '麻醉'),
    '会诊记录': ('会诊',),
}
SOURCE_SYSTEMS = ('his', 'lis', 'pacs', 'emr', 'nursing', 'scan', 'manual', 'other')


def _intake_summary(cid):
    """归集状态、文书清单与完整性预检（基础项 + 条件项）。"""
    case = db.get_case(cid)
    docs = db.list_documents(cid)
    pages = ingest.read_pages(os.path.join(config.CASES_DIR, cid))
    detected, missing, conditional_missing = [], [], []
    if pages:
        seg = segment.build(pages)
        detected = [d['name'] for d in seg['docs']]
        present = {d['type'] for d in seg['docs']}
        missing = [t for t in REQUIRED_DOCS if t not in present]
        # 条件性文书：只有病案里确已出现相关诊疗记录时，缺失才算缺口
        for name, triggers in CONDITIONAL_DOCS.items():
            if name in present:
                continue
            if any(t in d for d in present for t in triggers):
                conditional_missing.append(name)
    failed = [d for d in docs if d.get('status') == 'failed']
    ready = bool(pages) or bool(docs) or bool((case or {}).get('meta', {}).get('source_path'))
    by_source = {}
    for d in docs:
        key = d.get('source_system') or 'manual'
        by_source[key] = by_source.get(key, 0) + 1
    return {
        'case_id': cid,
        'visit_no': (case or {}).get('visit_no') or '',
        'visit_type': (case or {}).get('visit_type') or 'inpatient',
        'visit_status': (case or {}).get('visit_status') or 'in_hospital',
        'patient_name': (case or {}).get('patient_name') or '',
        'dept': (case or {}).get('dept') or '',
        'intake_status': (case or {}).get('intake_status') or 'ready',
        'documents': docs,
        'document_count': len(docs),
        'source_counts': by_source,
        'page_count': len(pages),
        'detected_docs': detected,
        'required_docs': list(REQUIRED_DOCS),
        'missing_docs': missing,
        'conditional_missing': conditional_missing,
        'failed_docs': [{'id': d['id'], 'filename': d['filename'], 'error': d.get('error')} for d in failed],
        'parsed': bool(pages),
        'ready': ready,
    }


@app.post('/api/cases/intake')
def open_intake(req: IntakeReq, request: Request):
    """按住院号/门诊号开户或续接一次就诊。"""
    user = _require(request, ('admin', 'qc'))
    visit_no = (req.visit_no or '').strip()
    if not visit_no:
        raise HTTPException(400, '请填写住院号或门诊就诊号')
    if req.visit_type not in ('inpatient', 'outpatient', 'emergency'):
        raise HTTPException(400, '就诊类型仅支持 inpatient/outpatient/emergency')
    existing = db.find_case_by_visit(visit_no)
    if existing:
        kw = {}
        for field, val in (('patient_name', (req.patient_name or '').strip()),
                           ('dept', (req.dept or '').strip()),
                           ('admission_date', (req.admission_date or '').strip())):
            if val and not existing.get(field):
                kw[field] = val
        # 出院是业务事件：可后补，且未归档时推进就诊状态
        discharge = (req.discharge_date or '').strip()
        if discharge and existing.get('visit_status') != 'archived':
            kw['discharge_date'] = discharge
            kw['visit_status'] = 'discharged'
        if kw:
            db.update_case(existing['id'], **kw)
        db.add_audit(user, 'intake_open', 'case', existing['id'], f'续接就诊 {visit_no}')
        return {'case_id': existing['id'], 'existed': True, 'case': db.get_case(existing['id'])}
    discharge = (req.discharge_date or '').strip()
    cid = db.create_case(
        patient_name=(req.patient_name or '').strip(), dept=(req.dept or '').strip(),
        source='intake', visit_no=visit_no, visit_type=req.visit_type,
        admission_date=(req.admission_date or '').strip(),
        discharge_date=discharge,
        intake_status='collecting', meta={'title': f'{visit_no} 病历'})
    if discharge:
        db.update_case(cid, visit_status='discharged')
    db.add_audit(user, 'intake_open', 'case', cid, f'新建就诊 {visit_no}')
    return {'case_id': cid, 'existed': False, 'case': db.get_case(cid)}


@app.get('/api/cases/{cid}/intake')
def intake_detail(cid: str):
    if not db.get_case(cid):
        raise HTTPException(404, '病例不存在')
    return _intake_summary(cid)


@app.delete('/api/cases/{cid}/documents/{did}')
def delete_document(cid: str, did: str, request: Request):
    """移除误传文书；已解析的病例需清空分页，下次质控重新按序归集。"""
    user = _require(request, ('admin', 'qc'))
    c = db.get_case(cid)
    doc = db.get_document(did)
    if not c or not doc or doc.get('case_id') != cid:
        raise HTTPException(404, '文书不存在')
    last = db.latest_run(cid)
    if last and last['status'] == 'running':
        raise HTTPException(400, '质控执行中，暂不能调整文书')
    if c.get('visit_status') == 'archived':
        raise HTTPException(400, '该病案已归档锁定，如需调整请先撤回归档')
    db.delete_document(did)
    if doc.get('file_path') and os.path.exists(doc['file_path']):
        try:
            os.remove(doc['file_path'])
        except OSError:
            pass
    _reset_parsed(cid)
    db.add_audit(user, 'document_delete', 'case', cid, f"移除文书 {doc.get('filename')}")
    return {'ok': True, 'intake': _intake_summary(cid)}


@app.post('/api/cases/{cid}/submit')
def submit_intake(cid: str, req: SubmitReq, request: Request):
    """归集完成后提交质控：先做完整性预检，缺项需确认后强制提交。"""
    user = _require(request, ('admin', 'qc'))
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    if req.mode not in ('standard', 'fast'):
        raise HTTPException(400, 'mode 仅支持 standard/fast')
    last = db.latest_run(cid)
    if last and last['status'] == 'running':
        return {'run_id': last['id'], 'already_running': True}
    if c.get('visit_status') == 'archived':
        raise HTTPException(400, '该病案已归档锁定，如需重新质控请先撤回归档')
    summary = _intake_summary(cid)
    if not summary['ready']:
        raise HTTPException(400, '尚未归集任何文书，无法提交质控')
    if summary['documents'] and not summary['parsed']:
        parsed = ingest.ingest_documents(cid, os.path.join(config.CASES_DIR, cid), summary['documents'])
        for item in parsed:
            db.update_document(item['id'], page_start=item['page_start'], page_end=item['page_end'],
                               pages=item['pages'], status=item['status'], error=item['error'])
        pages = ingest.read_pages(os.path.join(config.CASES_DIR, cid))
        if pages:
            db.update_case(cid, page_count=len(pages), status='ready')
        summary = _intake_summary(cid)
    if summary['failed_docs'] and not summary['parsed']:
        raise HTTPException(400, '全部文书解析失败，请检查文件格式后重新上传')
    need = list(summary['missing_docs']) + list(summary['conditional_missing'])
    need.extend('解析失败：' + d['filename'] for d in summary['failed_docs'])
    if need and not req.force:
        return {'ok': False, 'need_confirm': True, 'missing_docs': need,
                'message': '以下文书需确认：' + '、'.join(need)}
    rid = _launch_run(cid, req.mode, user)
    return {'ok': True, 'run_id': rid}


def _launch_run(cid, mode, user):
    rid = db.create_run(cid, mode)
    db.update_case(cid, intake_status='submitted')
    db.add_audit(user, 'run', 'case', cid, f'提交质控任务 {rid}（{mode}）')
    t = threading.Thread(target=pipeline.run_pipeline, args=(rid, cid, mode), daemon=True)
    t.start()
    return rid


@app.post('/api/cases/{cid}/archive')
def archive_case(cid: str, request: Request):
    """病案归档：锁定文书，之后不得再增删或重新质控。"""
    user = _require(request, ('admin', 'qc'))
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    if c.get('visit_status') == 'archived':
        return {'ok': True, 'already_archived': True, 'intake': _intake_summary(cid)}
    last = db.latest_run(cid)
    if not last or last['status'] != 'done':
        raise HTTPException(400, '需先完成质控才能归档')
    summary = _intake_summary(cid)
    if not summary['parsed']:
        raise HTTPException(400, '文书尚未解析或全部解析失败，不能归档')
    blockers = list(summary['missing_docs']) + list(summary['conditional_missing'])
    blockers.extend('解析失败：' + d['filename'] for d in summary['failed_docs'])
    if blockers:
        raise HTTPException(400, '文书仍不完整：' + '、'.join(blockers) + '，不能归档')
    db.update_case(cid, visit_status='archived', intake_status='archived')
    db.add_audit(user, 'archive', 'case', cid, f"病案归档（{last['id']}）")
    return {'ok': True, 'intake': _intake_summary(cid)}


@app.post('/api/cases/{cid}/unarchive')
def unarchive_case(cid: str, request: Request, reason: str = ''):
    """撤回归档：用于归档后确需修订的场景，需留痕。"""
    user = _require(request, ('admin', 'qc'))
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    if c.get('visit_status') != 'archived':
        return {'ok': True, 'intake': _intake_summary(cid)}
    db.update_case(cid, visit_status='discharged', intake_status='submitted')
    db.add_audit(user, 'unarchive', 'case', cid, f'撤回归档：{(reason or "未填写原因")[:80]}')
    return {'ok': True, 'intake': _intake_summary(cid)}


@app.post('/api/cases/upload')
async def upload(request: Request, file: UploadFile = File(...),
                 case_id: str = Form(''), doc_type: str = Form('auto'),
                 source_system: str = Form(''), external_id: str = Form(''),
                 doc_status: str = Form('final'), doc_time: str = Form('')):
    """接收单份文书。带 case_id 时归入该次就诊，否则新建待归类病例。"""
    user = _require(request, ('admin', 'qc'))
    ext = os.path.splitext(file.filename or '')[1].lower()
    if ext not in ALLOWED_DOC_EXT:
        raise HTTPException(400, '仅支持 PDF、DOCX、图片或文本文件')
    name = uuid.uuid4().hex + ext
    dest = os.path.join(config.UPLOAD_DIR, name)
    size = 0
    digest = hashlib.sha256()
    with open(dest, 'wb') as f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > 300 * 1024 * 1024:
                f.close()
                os.remove(dest)
                raise HTTPException(400, '文件超过 300MB')
            digest.update(chunk)
            f.write(chunk)
    sha = digest.hexdigest()
    src_sys = (source_system or '').strip()[:20]
    ext_id = (external_id or '').strip()[:64]
    doc_st = doc_status if doc_status in ('draft', 'final', 'signed') else 'final'
    if src_sys and src_sys not in SOURCE_SYSTEMS:
        os.remove(dest)
        raise HTTPException(400, '文书来源无效')
    cid = (case_id or '').strip()
    if cid:
        c = db.get_case(cid)
        if not c:
            os.remove(dest)
            raise HTTPException(404, '就诊不存在')
        if c.get('visit_status') == 'archived':
            os.remove(dest)
            raise HTTPException(400, '该病案已归档锁定，如需补充请先撤回归档')
        dup = db.find_document_by_external(cid, src_sys, ext_id) or db.find_document_by_hash(cid, sha)
        if dup:
            os.remove(dest)
            return {'case_id': cid, 'document': dup, 'duplicate': True}
    else:
        cid = db.create_case(source='upload', intake_status='collecting',
                             meta={'filename': file.filename})
    doc = db.add_document(cid, file.filename or name, dest, size, sha, doc_type or 'auto',
                          src_sys, ext_id, doc_st, doc_time)
    # 新增文书后旧分页不再完整：清空解析结果，下次质控按新文书全量归集
    reset = _reset_parsed(cid)
    db.add_audit(user, 'upload', 'case', cid, f'归集文书 {file.filename}（{size} bytes，来源 {src_sys or "手工"}）')
    return {'case_id': cid, 'document': doc, 'duplicate': False, 'reset_parsed': reset}


def _reset_parsed(cid):
    """文书变化后失效旧分页与页图缓存，保留已生成的报告文件。"""
    case_dir = os.path.join(config.CASES_DIR, cid)
    changed = False
    for sub in ('pages', 'pagecache', 'signatures'):
        p = os.path.join(case_dir, sub)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
            changed = True
    if changed:
        db.update_case(cid, page_count=0, status='created')
        for d in db.list_documents(cid):
            db.update_document(d['id'], page_start=None, page_end=None, pages=0, status='pending')
    return changed


@app.post('/api/cases/text')
async def upload_text(request: Request):
    _require(request, ('admin', 'qc'))
    data = await request.json()
    text = (data or {}).get('text') or ''
    if len(text.strip()) < 20:
        raise HTTPException(400, '文本内容过短')
    name = uuid.uuid4().hex + '.txt'
    dest = os.path.join(config.UPLOAD_DIR, name)
    with open(dest, 'w', encoding='utf-8') as f:
        f.write(text)
    cid = db.create_case(source='paste', meta={'filename': '粘贴文本.txt', 'source_path': dest})
    db.add_document(cid, '粘贴文本.txt', dest, len(text.encode('utf-8')),
                    hashlib.sha256(text.encode('utf-8')).hexdigest(), 'auto')
    db.update_case(cid, intake_status='ready')
    db.add_audit(_user(request), 'upload_text', 'case', cid, f'粘贴文本 {len(text)} 字')
    return {'case_id': cid, 'case': db.get_case(cid)}


@app.get('/api/cases/{cid}')
def get_case(cid: str):
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    c['latest_run'] = _public_run(db.latest_run(cid))
    c['documents'] = db.list_documents(cid)
    return c


@app.delete('/api/cases/{cid}')
def delete_case(cid: str, request: Request):
    _require(request, ('admin', 'qc'))
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    db.delete_case(cid)
    shutil.rmtree(os.path.join(config.CASES_DIR, cid), ignore_errors=True)
    db.add_audit(_user(request), 'delete_case', 'case', cid,
                 f"删除病例 {c.get('patient_name') or cid}")
    return {'ok': True}


@app.get('/api/cases/{cid}/signature/{name}')
def signature_image(cid: str, name: str):
    if not db.get_case(cid):
        raise HTTPException(404, '病例不存在')
    if not name or os.path.basename(name) != name or not name.lower().endswith('.png'):
        raise HTTPException(404, '签名图像不存在')
    p = os.path.join(config.CASES_DIR, cid, 'signatures', name)
    if not os.path.isfile(p):
        raise HTTPException(404, '签名图像不存在')
    return FileResponse(p, media_type='image/png')


@app.get('/api/cases/{cid}/pages/{no}')
def get_page(cid: str, no: int):
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    case_dir = os.path.join(config.CASES_DIR, cid)
    text = ingest.read_page(case_dir, no)
    if text is None:
        raise HTTPException(404, '页码不存在')
    return {'page': no, 'text': text, 'total': c.get('page_count') or ingest.count_pages(case_dir)}


@app.get('/api/cases/{cid}/page-image/{no}')
def page_image(cid: str, no: int, dpi: int = 150):
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    dpi = max(110, min(int(dpi), 200))
    p, mime = ingest.page_image(os.path.join(config.CASES_DIR, cid), c, no, dpi,
                                docs=db.list_documents(cid))
    if not p:
        raise HTTPException(404, '该病例没有原始扫描页')
    return FileResponse(p, media_type=mime)


@app.get('/api/cases/{cid}/pages')
def page_index(cid: str):
    pages = ingest.read_pages(os.path.join(config.CASES_DIR, cid))
    seg = segment.build(pages)
    return {'total': len(pages), 'documents': seg['docs'], 'types': seg['types']}


@app.post('/api/cases/{cid}/run')
def start_run(cid: str, req: RunReq, request: Request):
    _require(request, ('admin', 'qc'))
    c = db.get_case(cid)
    if not c:
        raise HTTPException(404, '病例不存在')
    last = db.latest_run(cid)
    if last and last['status'] == 'running':
        return {'run_id': last['id'], 'already_running': True}
    if c.get('visit_status') == 'archived':
        raise HTTPException(400, '该病案已归档锁定，如需重新质控请先撤回归档')
    if req.mode not in ('standard', 'fast'):
        raise HTTPException(400, 'mode 仅支持 standard/fast')
    if not _intake_summary(cid)['ready']:
        raise HTTPException(400, '尚未归集任何文书，无法提交质控')
    rid = _launch_run(cid, req.mode, _user(request))
    return {'run_id': rid}


@app.get('/api/runs/{rid}')
def get_run(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, '任务不存在')
    return _public_run(r)


@app.get('/api/runs/{rid}/result')
def get_result(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, '任务不存在')
    if r['status'] not in ('done',):
        return JSONResponse({'status': r['status'], 'progress': r['progress'],
                             'stage': r['stage'], 'stages': r['stages']}, status_code=202)
    findings = db.list_findings(rid)
    out = dict(r['result'])
    out.pop('report_file', None)
    out['findings'] = findings
    out['review'] = db.review_stats(rid)
    out['status'] = r['status']
    out['version'] = r.get('version') or 1
    return out


@app.post('/api/findings/{fid}/review')
def review(fid: str, req: ReviewReq, request: Request):
    user = _require(request, ('admin', 'qc'))
    if req.status not in ('confirmed', 'rejected', 'pending'):
        raise HTTPException(400, 'status 仅支持 confirmed/rejected/pending')
    rid = db.review_finding(fid, req.status, req.note, user)
    if not rid:
        raise HTTPException(404, '缺陷不存在')
    db.add_audit(user, 'review', 'finding', fid,
                 f"复核为 {req.status}" + (f"：{req.note[:80]}" if req.note else ''))
    out = {'ok': True, 'review': db.review_stats(rid)}
    candidate = rule_candidates.capture(db.get_finding(fid), user)
    if candidate:
        out['candidate'] = {'id': candidate['id'], 'occurrences': candidate['occurrences'],
                            'status': candidate['status']}
        db.add_audit(user, 'rule_candidate', 'rule_candidate', candidate['id'],
                     f"沉淀规则候选（{candidate['occurrences']} 次）：{candidate['title'][:60]}")
    out['finding'] = db.get_finding(fid)
    try:
        new = pipeline.recalculate(rid, note=f'复核后重算（{req.status}）', user=user,
                                   snapshot=False)
        out['result'] = {k: new.get(k) for k in
                         ('score', 'grade', 'version', 'deduction_total', 'veto',
                          'review', 'counts', 'sections')}
    except Exception as e:
        out['recalc_error'] = str(e)[:200]
    return out


@app.post('/api/runs/{rid}/review-submit')
def submit_review(rid: str, request: Request):
    """复核完成后提交：固化结果版本并重新生成报告。"""
    user = _require(request, ('admin', 'qc'))
    run = db.get_run(rid)
    if not run:
        raise HTTPException(404, '任务不存在')
    if run['status'] != 'done':
        raise HTTPException(409, '仅已完成的任务可提交复核')
    pending = db.review_stats(rid).get('pending', 0)
    if pending:
        raise HTTPException(409, f'仍有 {pending} 条缺陷未复核，请逐条确认或标记误报')
    try:
        result = pipeline.recalculate(rid, note='复核提交，固化结果版本', user=user,
                                      snapshot=True)
    except Exception as e:
        raise HTTPException(500, f'提交复核失败：{str(e)[:200]}')
    return {'ok': True, 'version': result.get('version'), 'score': result.get('score'),
            'grade': result.get('grade'), 'deduction_total': result.get('deduction_total'),
            'review': result.get('review')}


@app.get('/api/rule-candidates')
def rule_candidate_list(request: Request, status: str = '', limit: int = 50):
    _require(request, ('admin', 'qc'))
    candidates = db.list_rule_candidates(status, limit)
    for c in candidates:
        c['promoted'] = rule_candidates.is_promoted(c)
    return {'candidates': candidates, 'counts': db.rule_candidate_counts()}


@app.post('/api/rule-candidates/{cid}/decision')
def rule_candidate_decision(cid: str, req: CandidateDecisionReq, request: Request):
    admin = _require(request, ('admin',))
    if req.action not in ('accept', 'reject'):
        raise HTTPException(400, 'action 仅支持 accept/reject')
    candidate = db.decide_rule_candidate(cid, req.action, req.note, admin)
    if not candidate:
        raise HTTPException(404, '规则候选不存在')
    db.add_audit(admin, 'rule_candidate_decision', 'rule_candidate', cid,
                 f"{req.action}：{candidate['title'][:60]}"
                 + (f"（{req.note[:80]}）" if req.note else ''))
    out = {'ok': True, 'candidate': candidate}
    if req.action == 'accept':
        out['registry_entry'] = rule_candidates.registry_entry(candidate)
    return out


# ---------------- 规则制定：草稿 → 确认生效 ----------------
def _draft_title(entry, fallback=''):
    return ((fallback or entry.get('name') or entry.get('title') or entry.get('id') or '')
            .strip()[:200])


@app.get('/api/rule-drafts')
def rule_draft_list(request: Request, domain: str = '', status: str = '', limit: int = 100):
    _require(request, ('admin', 'qc'))
    return {'drafts': db.list_rule_drafts(domain, status, limit),
            'counts': db.rule_draft_counts(domain),
            'backups': rule_drafts.list_backups(),
            'rule_set_version': rulereg.version()}


@app.post('/api/rule-drafts')
def rule_draft_create(req: RuleDraftReq, request: Request):
    user = _require(request, ('admin', 'qc'))
    if req.domain not in rule_drafts.DOMAINS:
        raise HTTPException(400, 'domain 仅支持 record_qc / contract_review')
    if req.kind not in ('new', 'revise'):
        raise HTTPException(400, 'kind 仅支持 new / revise')
    try:
        entry = rule_drafts.normalize(req.domain, req.payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    title = _draft_title(entry, req.title)
    draft = db.create_rule_draft(req.domain, req.kind, title, entry, user)
    db.add_audit(user, 'rule_draft_create', 'rule_draft', draft['id'],
                 f"{req.domain} · {req.kind} · {title}")
    return draft


@app.patch('/api/rule-drafts/{did}')
def rule_draft_update(did: str, req: RuleDraftPatch, request: Request):
    user = _require(request, ('admin', 'qc'))
    draft = db.get_rule_draft(did)
    if not draft:
        raise HTTPException(404, '规则草稿不存在')
    if draft['status'] != 'draft':
        raise HTTPException(400, '只有草稿状态的规则可以修改')
    try:
        entry = rule_drafts.normalize(draft['domain'], req.payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    title = _draft_title(entry, req.title)
    updated = db.update_rule_draft(did, title, entry)
    db.add_audit(user, 'rule_draft_update', 'rule_draft', did, title)
    return updated


@app.delete('/api/rule-drafts/{did}')
def rule_draft_delete(did: str, request: Request):
    user = _require(request, ('admin', 'qc'))
    draft = db.get_rule_draft(did)
    if not draft:
        raise HTTPException(404, '规则草稿不存在')
    if draft['status'] != 'draft':
        raise HTTPException(400, '只有草稿状态的规则可以删除')
    db.delete_rule_draft(did)
    db.add_audit(user, 'rule_draft_delete', 'rule_draft', did, draft['title'])
    return {'ok': True}


@app.post('/api/rule-drafts/{did}/decision')
def rule_draft_decision(did: str, req: RuleDraftDecision, request: Request):
    admin = _require(request, ('admin',))
    if req.action not in ('approve', 'reject'):
        raise HTTPException(400, 'action 仅支持 approve / reject')
    draft = db.get_rule_draft(did)
    if not draft:
        raise HTTPException(404, '规则草稿不存在')
    if draft['status'] != 'draft':
        raise HTTPException(400, '该草稿已处理，不能重复决策')
    if req.action == 'reject':
        out = db.decide_rule_draft(did, 'rejected', req.note, admin)
        db.add_audit(admin, 'rule_draft_reject', 'rule_draft', did,
                     f"{draft['title'][:60]}" + (f"（{req.note[:80]}）" if req.note else ''))
        return {'draft': out}
    try:
        applied = rule_drafts.apply(draft)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    out = db.decide_rule_draft(did, 'approved', req.note, admin,
                               applied_id=applied['entry'].get('id', ''),
                               backup=applied['backup'],
                               applied_at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    db.add_audit(admin, 'rule_draft_approve', 'rule_draft', did,
                 f"{draft['domain']} · {applied['entry'].get('id', '')} · {draft['title'][:60]}"
                 + (f"（{req.note[:80]}）" if req.note else ''))
    return {'draft': out, 'applied': applied, 'rule_set_version': rulereg.version()}


@app.post('/api/rule-set/restore')
def rule_set_restore(req: RuleSetRestoreReq, request: Request):
    admin = _require(request, ('admin',))
    try:
        out = rule_drafts.restore(req.backup)
    except LookupError:
        raise HTTPException(404, '备份不存在')
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.add_audit(admin, 'rule_set_restore', 'rule_set', req.backup,
                 f"回滚到备份 {req.backup}")
    return out


@app.get('/api/contract-rules')
def contract_rules():
    return {'rules': contracts.rule_catalog(), 'custom': contracts.load_custom_rules()}


@app.get('/api/runs/{rid}/versions')
def run_versions(rid: str):
    if not db.get_run(rid):
        raise HTTPException(404, '任务不存在')
    return {'versions': db.list_result_versions(rid)}


@app.get('/api/runs/{rid}/versions/{version}')
def run_version_detail(rid: str, version: int):
    v = db.get_result_version(rid, version)
    if not v:
        raise HTTPException(404, '版本不存在')
    return v


@app.get('/api/runs/{rid}/report')
def download_report(rid: str, inline: int = 0, v: int = 0):
    r = db.get_run(rid)
    if not r or r['status'] != 'done':
        raise HTTPException(404, '报告尚未生成')
    if v < 0:
        raise HTTPException(400, '报告版本必须为正整数')
    try:
        p = pipeline.ensure_report(r, v or None)
    except FileNotFoundError:
        raise HTTPException(404, '报告版本不存在')
    if inline:
        return FileResponse(p, media_type='text/html; charset=utf-8')
    return FileResponse(p, media_type='text/html; charset=utf-8',
                        filename=f"病历质控报告_{rid}_v{v or (r.get('version') or 1)}.html")


@app.get('/api/runs/{rid}/export')
def export_json(rid: str):
    r = db.get_run(rid)
    if not r or r['status'] != 'done':
        raise HTTPException(404, '报告尚未生成')
    c = db.get_case(r['case_id'])
    pages = ingest.read_pages(os.path.join(config.CASES_DIR, r['case_id']))
    seg = segment.build(pages)
    data = report.export_json(c, r, r['result'], db.list_findings(rid),
                              r['result'].get('facts', {}), seg, r['stages'])
    return JSONResponse(data, headers={
        'Content-Disposition': f'attachment; filename="qc_{rid}.json"'})


@app.get('/api/rules')
def rules_api():
    return {'rules': scoring.rule_catalog(), 'sections': config.SECTIONS,
            'rule_set_version': rulereg.version(),
            'insurance': {'catalog': inscatalog.meta(),
                          'rules': [{'id': r.id, 'name': r.name, 'source': r.source,
                                     'rule_code': r.rule_code, 'deduction': r.score}
                                    for r in rulereg.by_origin('insurance')]}}


@app.get('/api/settings')
def get_settings():
    return config.public_settings()


@app.post('/api/settings')
def save_settings(req: SettingsReq, request: Request):
    admin = _require(request, ('admin',))
    d = req.dict()
    if d.get('api_key'):
        d['api_key'] = '***'
    db.add_audit(admin, 'settings', 'system', '', json.dumps(d, ensure_ascii=False))
    return config.apply_settings(req.dict())


@app.post('/api/settings/test')
def test_settings(request: Request, req: SettingsTestReq = None):
    _require(request, ('admin',))
    try:
        probe = llm.probe(base_url=(req.base_url if req else '') or None,
                          api_key=(req.api_key if req else '') or None,
                          model=(req.model if req else '') or None,
                          timeout=(req.timeout if req else 0) or None)
        return {'ok': True, **probe}
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e)[:300]}, status_code=400)


@app.get('/api/system/info')
def system_info():
    return {
        'app': '医案智控 MRQC',
        'version': app.version,
        'python': host_platform.python_version(),
        'os': f'{host_platform.system()} {host_platform.release()}',
        'arch': host_platform.machine(),
        'data_dir': config.DATA_DIR,
        'settings_path': config.SETTINGS_PATH,
        'auth_enabled': config.AUTH_ENABLED,
        'llm_enabled': config.LLM_ENABLED,
        'model': config.MODEL,
        'base_url': config.BASE_URL,
    }


@app.get('/api/rule-docs')
def list_rule_docs():
    return {'docs': ruledocs.list_docs()}


@app.get('/api/rule-docs/{name}')
def get_rule_doc(name: str):
    content = ruledocs.read_doc(name)
    if not content and not os.path.exists(os.path.join(config.RULES_DIR, name)):
        raise HTTPException(404, '规则文档不存在')
    return {'name': name, 'content': content}


@app.post('/api/rule-docs')
def add_rule_doc(req: RuleDocReq, request: Request):
    admin = _require(request, ('admin',))
    if not req.content.strip():
        raise HTTPException(400, '规则内容不能为空')
    name = ruledocs.save_doc(req.name, req.content)
    db.add_audit(admin, 'rule_doc_save', 'rule_doc', name, '保存规则文档')
    return {'ok': True, 'name': name, 'docs': ruledocs.list_docs()}


@app.post('/api/rule-docs/upload')
async def upload_rule_doc(request: Request, file: UploadFile = File(...)):
    admin = _require(request, ('admin',))
    raw = await file.read()
    try:
        content = raw.decode('utf-8')
    except UnicodeDecodeError:
        content = raw.decode('gb18030', 'ignore')
    name = ruledocs.save_doc(file.filename or 'rules.md', content)
    db.add_audit(admin, 'rule_doc_upload', 'rule_doc', name, f'上传规则文档 {file.filename}')
    return {'ok': True, 'name': name, 'docs': ruledocs.list_docs()}


@app.delete('/api/rule-docs/{name}')
def remove_rule_doc(name: str, request: Request):
    admin = _require(request, ('admin',))
    ruledocs.delete_doc(name)
    db.add_audit(admin, 'rule_doc_delete', 'rule_doc', name, '删除规则文档')
    return {'ok': True, 'docs': ruledocs.list_docs()}


@app.get('/api/runs/{rid}/report.docx')
def download_docx(rid: str):
    r = db.get_run(rid)
    if not r or r['status'] != 'done':
        raise HTTPException(404, '报告尚未生成')
    c = db.get_case(r['case_id'])
    p = os.path.join(config.CASES_DIR, r['case_id'], f"report_{rid}_v{r.get('version') or 1}.docx")
    report.build_docx(c, r, r['result'], db.list_findings(rid), r['result'].get('facts', {}),
                      None, r['stages'], p)
    return FileResponse(p, filename=f"病历质控报告_{rid}.docx",
                        media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


# ---------------- 批量质控 ----------------
BATCH_ALLOWED = ('.pdf', '.docx', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff', '.txt', '.md')


def _run_batch(bid, case_ids, mode):
    ok = fail = 0
    for cid in case_ids:
        try:
            rid = db.create_run(cid, mode)
            pipeline.run_pipeline(rid, cid, mode)
            r = db.get_run(rid)
            if r and r['status'] == 'done':
                ok += 1
            else:
                fail += 1
        except Exception:
            fail += 1
        db.update_batch(bid, done=ok, failed=fail)
    db.update_batch(bid, status='done', done=ok, failed=fail,
                    finished_at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    db.add_audit(None, 'batch_done', 'batch', bid, f'批量质控完成：成功 {ok}，失败 {fail}')


@app.post('/api/batches')
async def create_batch(request: Request, files: List[UploadFile] = File(...), mode: str = Form('standard')):
    user = _require(request, ('admin', 'qc'))
    if mode not in ('standard', 'fast'):
        mode = 'standard'
    if not files or len(files) > 50:
        raise HTTPException(400, '请选择 1–50 份病历文件')
    case_ids = []
    for f in files:
        ext = os.path.splitext(f.filename or '')[1].lower()
        if ext not in BATCH_ALLOWED:
            continue
        dest = os.path.join(config.UPLOAD_DIR, uuid.uuid4().hex + ext)
        with open(dest, 'wb') as out:
            while True:
                chunk = await f.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        cid = db.create_case(source='upload', intake_status='ready',
                             meta={'filename': f.filename, 'source_path': dest})
        case_ids.append(cid)
    if not case_ids:
        raise HTTPException(400, '没有可受理的文件')
    bid = db.create_batch(f'批量质控 {datetime.datetime.now():%m-%d %H:%M}',
                          case_ids, mode, user.get('display_name') or user.get('username'))
    db.add_audit(user, 'batch', 'batch', bid, f'批量提交 {len(case_ids)} 份，模式 {mode}')
    threading.Thread(target=_run_batch, args=(bid, case_ids, mode), daemon=True).start()
    return {'batch_id': bid, 'total': len(case_ids)}


@app.get('/api/batches')
def batches():
    return {'batches': db.list_batches()}


@app.get('/api/batches/{bid}')
def batch_detail(bid: str):
    b = db.get_batch(bid)
    if not b:
        raise HTTPException(404, '批次不存在')
    cases = []
    for cid in b['case_ids']:
        c = db.get_case(cid)
        if not c:
            continue
        r = db.latest_run(cid)
        res = (r or {}).get('result') or {}
        cases.append({'case_id': cid, 'patient_name': c.get('patient_name') or '',
                      'record_no': c.get('record_no') or '',
                      'status': (r or {}).get('status') or 'pending',
                      'run_id': (r or {}).get('id'),
                      'score': res.get('score'), 'grade': res.get('grade')})
    b['cases'] = cases
    return b


@app.get('/api/batches/{bid}/export')
def export_batch(bid: str):
    b = db.get_batch(bid)
    if not b:
        raise HTTPException(404, '批次不存在')
    tmp_dir = os.path.join(config.DATA_DIR, 'tmp')
    os.makedirs(tmp_dir, exist_ok=True)
    zp = os.path.join(tmp_dir, f'{bid}.zip')
    count = 0
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED) as z:
        for cid in b['case_ids']:
            c = db.get_case(cid)
            r = db.latest_run(cid)
            if not c or not r or r['status'] != 'done':
                continue
            p = pipeline.ensure_report(r)
            if os.path.isfile(p):
                tag = '_'.join(x for x in [(c.get('patient_name') or cid), (c.get('record_no') or '')] if x)
                z.write(p, f'{tag}_{r["id"]}.html')
                count += 1
    if not count:
        if os.path.exists(zp):
            os.remove(zp)
        raise HTTPException(400, '该批次暂无可导出的质控报告')
    return FileResponse(zp, filename=f'批量质控报告_{bid}.zip', media_type='application/zip')
