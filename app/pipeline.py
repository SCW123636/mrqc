"""质控流水线：解析 -> 结构化 -> 形式质控 -> 内涵质控 -> 评分 -> 报告。"""
import datetime, json, os, threading, time, traceback
from . import (config, db, ingest, segment, extract, rules, insrules, sigcheck, semantic,
               scoring, report, deident, llm, rulereg, case_tools)

# 全局质控闸门：单进程内同一时间只跑一个任务，避免页图与 OCR 模型并发叠加内存
_RUN_GATE = threading.Semaphore(1)


def _stage(run_id, stages, key, status, message='', seconds=None, progress=None):
    for s in stages:
        if s['key'] == key:
            s['status'] = status
            s['message'] = message
            if seconds is not None:
                s['seconds'] = round(seconds, 1)
            break
    kw = {'stages': stages}
    if progress is not None:
        kw['progress'] = progress
        kw['stage'] = key
    db.update_run(run_id, **kw)


def _count_docs(seg):
    return '、'.join(f"{d['name']}{len(d['pages'])}页" for d in seg['docs'][:4]) + \
           (f" 等{len(seg['docs'])}类" if len(seg['docs']) > 4 else '')


def run_pipeline(run_id, case_id, mode='standard'):
    """排队执行：前序任务未结束时更新为“排队中”，拿到闸门后再进入实际流程。"""
    if not _RUN_GATE.acquire(blocking=False):
        run = db.get_run(run_id)
        if run:
            _stage(run_id, run['stages'], 'ingest', 'running',
                   '排队中：等待前序质控任务完成…', progress=0)
        _RUN_GATE.acquire()
    try:
        _run_pipeline(run_id, case_id, mode)
    finally:
        _RUN_GATE.release()


def _run_pipeline(run_id, case_id, mode='standard'):
    t_all = time.time()
    llm.reset_usage()
    case_tools.reset_calls()
    run = db.get_run(run_id)
    case = db.get_case(case_id)
    stages = run['stages']
    case_dir = os.path.join(config.CASES_DIR, case_id)
    progress = 0

    def done_stage(key, msg, t0):
        nonlocal progress
        progress = min(99, progress + STAGE_WEIGHT[key])
        _stage(run_id, stages, key, 'done', msg, time.time() - t0, progress)

    try:
        # 1 解析
        t0 = time.time()
        _stage(run_id, stages, 'ingest', 'running', '正在解析病例文件…', progress=2)
        pages = ingest.read_pages(case_dir)
        if not pages:
            docs = db.list_documents(case_id)
            if docs:
                # 多文书归集：按文书顺序解析为同一次就诊的连续分页
                parsed = ingest.ingest_documents(
                    case_id, case_dir, docs,
                    lambda ratio, m: _stage(run_id, stages, 'ingest', 'running', m,
                                            progress=2 + 10 * ratio))
                for it in parsed:
                    db.update_document(it['id'], page_start=it['page_start'], page_end=it['page_end'],
                                       pages=it['pages'], status=it['status'], error=it['error'])
                if not any(it['pages'] for it in parsed):
                    err = next((it['error'] for it in parsed if it['error']), '未解析出任何文本')
                    raise FileNotFoundError(f'文书解析失败：{err}')
                pages = ingest.read_pages(case_dir)
            else:
                src = (case.get('meta') or {}).get('source_path')
                if not src or not os.path.exists(src):
                    raise FileNotFoundError('病例文件不存在，无法解析')
                ingest.ingest_file(src, case_dir,
                                   lambda d, t, m: _stage(run_id, stages, 'ingest', 'running', m, progress=2 + 10 * d / max(t, 1)))
                pages = ingest.read_pages(case_dir)
        db.update_case(case_id, page_count=len(pages))
        done_stage('ingest', f'已解析 {len(pages)} 页文本', t0)

        # 2 结构化
        t0 = time.time()
        _stage(run_id, stages, 'structure', 'running', '正在识别文书与关键要素…', progress=16)
        seg = segment.build(pages)
        facts = extract.extract(pages, seg)
        facts_d = extract.to_display(facts)
        summary = extract.to_display(extract.summary(facts))
        db.update_case(case_id, patient_name=summary.get('name') or '',
                       record_no=summary.get('record_no') or '', dept=summary.get('dept') or '',
                       page_count=len(pages), status='structured')
        done_stage('structure', f"识别 {len(seg['docs'])} 类文书，{len(facts['diagnoses']['list'])} 条出院诊断", t0)

        # 3 脱敏（送模型前）
        t0 = time.time()
        _stage(run_id, stages, 'deident', 'running', '正在识别并脱敏身份信息…', progress=32)
        red_pages, mapping, dstat = deident.redact_pages(pages, facts)
        done_stage('deident', f"已脱敏 {dstat['total']} 处身份标识（{len(dstat['items'])} 类）", t0)

        # 4 形式质控
        t0 = time.time()
        _stage(run_id, stages, 'rules', 'running', '正在执行形式质控规则…', progress=42)
        formal = rules.run(pages, seg, facts)
        done_stage('rules', f'命中 {len(formal)} 项形式缺陷', t0)

        # 4.2 医保用药合规核查（2025年国家医保药品目录，仅提示、不计入病历质量分）
        t0 = time.time()
        _stage(run_id, stages, 'insurance', 'running', '正在核查医保用药与限定支付范围…', progress=48)
        ins_findings, ins_summary = [], {}
        try:
            ins_findings, ins_summary = insrules.run(pages, seg, facts)
            st = ins_summary.get('stats') or {}
            done_stage('insurance',
                       f"匹配目录药品 {st.get('matched', 0)} 种，命中医保提示 {len(ins_findings)} 项", t0)
        except Exception as e:
            traceback.print_exc()
            ins_summary = {'note': f'医保用药核查失败：{type(e).__name__}: {e}',
                           'stats': {}, 'matched': [], 'catalog': insrules.inscatalog.meta()}
            _stage(run_id, stages, 'insurance', 'error', str(e)[:160], time.time() - t0, 50)

        # 4.5 签名图像核验（OCR 定位签名栏 + 墨迹检测，仅作人工复核证据，不参与评分）
        t0 = time.time()
        _stage(run_id, stages, 'sigcheck', 'running', '正在核验签名区域图像…', progress=52)
        try:
            sigres = sigcheck.run(case_id, case_dir, case, pages, seg, docs=db.list_documents(case_id))
            sigcheck.attach(formal, sigres, seg)
            if sigres.get('available'):
                sm = sigres.get('summary') or {}
                done_stage('sigcheck',
                           f"核验 {sigres.get('pages_checked', 0)} 页签名栏：检出笔迹 {sm.get('ink', 0)}、"
                           f"未检出 {sm.get('blank', 0)}、不确定 {sm.get('uncertain', 0)}（需人工复核）", t0)
            else:
                _stage(run_id, stages, 'sigcheck', 'skipped', sigres.get('reason', '未执行'), 0, 56)
                progress = 56
        except Exception as e:
            traceback.print_exc()
            sigres = {'available': False, 'checks': [], 'summary': {},
                      'reason': f'签名图像核验失败：{type(e).__name__}: {e}'}
            _stage(run_id, stages, 'sigcheck', 'error', sigres['reason'][:160], time.time() - t0, 56)
            progress = 56

        # 5 内涵质控（使用脱敏文本）
        t0 = time.time()
        sem, sem_stats, sem_err = [], [], ''
        if mode == 'fast':
            _stage(run_id, stages, 'semantic', 'skipped', '快速：跳过内涵质控', 0, progress + 32)
            progress += 32
            sem_stats = [{'check': '全部', 'status': 'skipped', 'error': '快速未执行'}]
        elif not config.LLM_ENABLED:
            _stage(run_id, stages, 'semantic', 'skipped', '未配置模型 API Key，仅执行形式质控', 0, progress + 32)
            progress += 32
            sem_stats = [{'check': '全部', 'status': 'skipped', 'error': '未配置模型'}]
        else:
            _stage(run_id, stages, 'semantic', 'running', '正在核验诊断、用药与诊疗逻辑…', progress=56)
            red_facts = deident.redact_facts(facts)
            sem, sem_stats, sem_err = semantic.run(
                red_pages, seg, red_facts,
                progress=lambda d, t, m: _stage(run_id, stages, 'semantic', 'running', m,
                                                progress=56 + 24 * d / max(t, 1)))
            for item in sem:
                for k in ('title', 'evidence', 'analysis', 'suggestion', 'doc'):
                    item[k] = deident.restore(item.get(k) or '', mapping)
            # 形式规则已覆盖的确定性问题，不再由模型重复报告
            formal_text = ' '.join(f['title'] for f in formal)
            sem = [s for s in sem if not any(
                kw in s['title'] and kw in formal_text
                for kw in ('心功能', '入院时间', '年龄', '签名', '编码', '知情同意'))]
            if sem_err and not sem:
                _stage(run_id, stages, 'semantic', 'error', sem_err[:160], time.time() - t0, 80)
                progress += 24
            else:
                done_stage('semantic', f'完成 {len(sem_stats)} 个质控点，发现 {len(sem)} 项内涵缺陷'
                                        + ('（部分失败）' if sem_err else ''), t0)

        # 6 评分
        t0 = time.time()
        _stage(run_id, stages, 'score', 'running', '正在计算得分与等级…', progress=84)
        findings = formal + sem + ins_findings
        result = scoring.compute(findings)
        result['deident'] = dstat
        result['stages'] = stages
        result['semantic_stats'] = sem_stats
        result['semantic_error'] = sem_err
        result['signature_checks'] = sigres
        result['insurance'] = ins_summary
        result['llm_usage'] = llm.usage()
        result['llm_calls'] = llm.calls()
        result['tool_usage'] = case_tools.call_summary()
        db.save_findings(run_id, case_id, findings)
        saved = db.list_findings(run_id)
        result['review'] = db.review_stats(run_id)
        done_stage('score', f"{result['score']} 分 / {result['grade']}", t0)

        # 7 报告
        t0 = time.time()
        _stage(run_id, stages, 'report', 'running', '正在生成质控报告…', progress=92)
        result.update({
            'patient': summary, 'diagnoses': facts['diagnoses']['list'],
            'documents': seg['docs'], 'admission_time': result.get('admission_time'),
            'discharge_time': result.get('discharge_time'),
        })
        result['admission_time'] = facts_d['admission_time']['dt']
        result['discharge_time'] = facts_d['discharge_time']['dt']
        result['facts'] = facts_d
        result['version'] = 1
        result['rule_set_version'] = rulereg.version()
        report_path = os.path.join(case_dir, f'report_{run_id}_v1.html')
        report.build(case, run, result, saved, facts_d, seg, stages, report_path)
        result['report_file'] = report_path
        result['report_url'] = f'/api/runs/{run_id}/report'
        result['seconds'] = round(time.time() - t_all, 1)
        _stage(run_id, stages, 'report', 'done', '报告已生成', time.time() - t0, 100)
        db.add_result_version(run_id, 1, result, saved, '初始质控', None)
        db.set_report(run_id, 1, report_path)
        db.update_run(run_id, status='done', stage='report', progress=100,
                      finished_at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                      stages=stages, result=result, version=1)
        db.add_audit(None, 'run', 'run', run_id,
                     f"完成质控：{result.get('score')}分 / {result.get('grade')}（{len(saved)}项缺陷）")
        db.update_case(case_id, status='done')
    except Exception as e:
        traceback.print_exc()
        for s in stages:
            if s['status'] == 'running':
                s['status'] = 'error'
                s['message'] = f'{type(e).__name__}: {e}'
        db.update_run(run_id, status='failed', stages=stages, error=f'{type(e).__name__}: {e}',
                      finished_at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        db.update_case(case_id, status='failed')


STAGE_WEIGHT = {'ingest': 11, 'structure': 15, 'deident': 7, 'rules': 12, 'insurance': 8,
                'sigcheck': 5, 'semantic': 25, 'score': 5, 'report': 12}


def ensure_report(run, version=None):
    version = version or run.get('version') or 1
    path = os.path.join(config.CASES_DIR, run['case_id'], f"report_{run['id']}_v{version}.html")
    if os.path.isfile(path):
        return path
    saved = db.get_result_version(run['id'], version)
    if saved:
        result = saved['snapshot']['result']
        findings = saved['snapshot']['findings']
    elif version == (run.get('version') or 1):
        result = run['result']
        findings = db.list_findings(run['id'])
    else:
        raise FileNotFoundError('报告版本不存在')
    case = db.get_case(run['case_id'])
    report.build(case, run, result, findings, result.get('facts') or {},
                 {'docs': result.get('documents') or []}, result.get('stages') or run['stages'], path)
    db.set_report(run['id'], version, path)
    return path


def recalculate(run_id, note='', user=None, snapshot=True):
    """复核后重算评分。snapshot=False 仅就地刷新评分（逐条复核用）；
    snapshot=True 生成新结果版本并重新出报告（提交复核/手动重算用）。"""
    run = db.get_run(run_id)
    if not run:
        raise RuntimeError('任务不存在')
    if run['status'] != 'done':
        raise RuntimeError('仅已完成的任务可重算')
    findings = db.list_findings(run_id)
    result = dict(run.get('result') or {})
    result.update(scoring.compute(findings))
    result['review'] = db.review_stats(run_id)
    result['recalculated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    if not snapshot:
        result['version'] = run.get('version') or 1
        result.pop('report_file', None)
        db.update_run(run_id, result=result)
        return result

    case = db.get_case(run['case_id'])
    latest = db.latest_version_no(run_id)
    if latest == 0:
        base_path = ensure_report(run, 1)
        db.add_result_version(run_id, 1, run.get('result') or {}, findings,
                              '历史结果补录（版本机制启用前）', None)
        if base_path and os.path.exists(base_path):
            db.set_report(run_id, 1, base_path)
        latest = 1
    version = latest + 1
    result['version'] = version
    case_dir = os.path.join(config.CASES_DIR, run['case_id'])
    pages = ingest.read_pages(case_dir)
    seg = segment.build(pages) if pages else {'docs': []}
    facts = result.get('facts') or {}
    stages = run.get('stages') or []
    report_path = os.path.join(case_dir, f'report_{run_id}_v{version}.html')
    report.build(case, run, result, findings, facts, seg, stages, report_path)
    result['report_file'] = report_path

    db.add_result_version(run_id, version, result, findings,
                          note or f'复核后重算生成 v{version}', user)
    db.set_report(run_id, version, report_path)
    db.update_run(run_id, result=result, version=version)
    db.add_audit(user, 'recalc', 'run', run_id,
                 f"生成结果版本 v{version}：{result.get('score')}分 / {result.get('grade')}")
    return result
