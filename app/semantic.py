"""内涵质控：病例检索/编码/药品工具辅助，多质控点并行。"""
import json, re, traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from . import config, llm, case_tools, extract, ruledocs, rulereg

SYSTEM = (
    "你是三级甲等医院病案质控专家，依据《院内病历质量检查评分规则（2021版配置）》"
    "与上海市病历质控要求，负责病历内涵质控。必须基于病历原文判断，不得凭记忆臆断。\n"
    "可用工具：search_record（跨页检索）、get_record_page（读整页）、lookup_icd（编码校验）、"
    "calc_date（时限计算）、lookup_drug（药品知识）。涉及编码、药品、跨文书证据时必须调用工具。\n"
    "时限性（入院记录24小时、首次病程8小时、主治医师首次查房48小时、出院记录24小时、首页24小时等）"
    "与单项否决判定由规则引擎负责，不要作为内涵缺陷报告；不要报告“查房超时/文书超时”。\n"
    "院表重点核查：①诊断依据与主要诊断选择；②诊疗措施与诊断对应；③抗菌药物分级管理，"
    "特殊使用级应有会诊或审批依据，药敏回报后及时调整；④会诊意见是否在病程中记录执行情况；"
    "⑤危重、输血、有创操作、抢救记录及效果评价；⑥知情同意替代方案与72小时内病情沟通；"
    "⑦出院前48小时内上级医师同意出院的记录；⑧围手术期术前讨论、术后首次病程与主刀查房。\n"
    "只报告有明确原文依据的缺陷；依据不足但临床可疑的，缺陷标题以“[存疑]”开头，严重程度填“轻微”，置信度不高于0.6。\n"
    "每条缺陷必须填写页码（整数），页码必须来自 search_record 或 get_record_page 的实际返回。\n"
    "原文依据必须是该页逐字复制的连续原文，至少15字；不改写、不省略、不拼接跨页内容，"
    "不要在原文依据中加引号、页码说明或判断。推理及其他页的对照放在分析中。无法核实的不要报告。\n"
    "最终只输出一个JSON对象，不要输出解释性文字：\n"
    '{"findings":[{"有缺陷":true,"缺陷标题":"...","缺陷类别":"诊断依据/诊疗逻辑/用药合理性/病历内涵",'
    '"严重程度":"严重|一般|轻微","页码":12,"文书":"入院记录","原文依据":"引用病历原文，至少15字",'
    '"分析":"...","修改建议":"...","置信度":0.8}]}\n'
    "无缺陷时输出 {\"findings\":[]}。"
)

CHECK_TASKS = [
    ('S-DX-01', '逐一核验出院诊断（重点：主要诊断、肝功能不全、低蛋白血症、血容量不足性休克、上消化道出血）'
                '是否有病史、查体、化验、影像或病原学依据支持。若诊断成立但关键依据缺失或与检验结果矛盾，'
                '以“[存疑]”标注并说明缺什么依据。必须检索相关化验与影像原文。'),
    ('S-DX-02', '依据主要诊断选择原则（本次住院对健康危害最大、消耗医疗资源最多、住院时间最长的诊断），'
                '判断首页主要诊断是否合适。若主诊断与入院主诉、主要治疗、资源消耗明显不符才报缺陷；'
                '合理则输出空。'),
    ('S-LOGIC-01', '核查主要诊断及危重诊断是否有相对应的医嘱和病程处置，例如：抗感染治疗与感染诊断、'
                   '扩容/升压与休克、禁食/抑酸/止血与上消化道出血、输血与重度贫血。'
                   '只有诊断成立却找不到对应处置（或处置与诊断明显矛盾）时才报缺陷，并引用医嘱或病程原文。'),
    ('S-MED-01', '核查抗菌药物与病原学/药敏结果是否一致，重点关注碳青霉烯耐药鲍曼不动杆菌（CRAB）等耐药菌；'
                 '核查特殊使用级抗菌药物会诊、禁忌与配伍。必须调用 lookup_drug 和 search_record 核实，'
                 '并区分“早期经验性用药”与“药敏回报后未及时调整”。'),
    ('S-QUAL-01', '抽查上级医师查房、危重/输血/有创操作相关病程记录，判断是否体现病情分析、诊断修正、'
                  '诊疗方案调整及效果评价；是否简单复制、缺少上级医师实质性意见。仅报明显缺陷。'),
]

# 质控点的名称、维度、扣分等元数据来自规则注册表；此处只保留任务指令
CHECKS = [dict(rulereg.get(rid).check_view(), task=task)
          for rid, task in CHECK_TASKS if rulereg.is_enabled(rid)]


def _parse_json(text):
    if not isinstance(text, str) or not text.strip():
        return None
    text = re.sub(r'^```(?:json)?\s*\n?(.*?)\n?```$', r'\1', text.strip(), flags=re.S)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _locate(pages, evidence, preferred=None):
    quote = re.sub(r'\s', '', evidence)
    if len(quote) < 15:
        return None
    matches = [no for no, text in pages.items() if quote in re.sub(r'\s', '', text)]
    if preferred in matches:
        return preferred
    return matches[0] if len(matches) == 1 else None


def _normalize(item, check, pages):
    if not isinstance(item, dict) or not item.get('有缺陷', True):
        return None
    title = item.get('缺陷标题') or item.get('缺陷类别') or ''
    evidence = item.get('原文依据') or ''
    if not isinstance(title, str) or not title.strip() or not isinstance(evidence, str):
        return None
    title, evidence = title.strip(), evidence.strip()
    page = item.get('页码')
    if not isinstance(page, (int, str)) or isinstance(page, bool):
        page = None
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = None
    page = _locate(pages, evidence, page)
    if page is None:
        return None
    sev = str(item.get('严重程度') or '一般')
    if sev not in ('严重', '一般', '轻微'):
        sev = '一般'
    try:
        conf = float(item.get('置信度', 0.7))
    except (TypeError, ValueError):
        conf = 0.7
    conf = max(0.05, min(1.0, conf))
    deduct = check['deduction'] if sev != '轻微' else min(1, check['deduction'])
    if '存疑' in title:
        sev = '轻微'
        deduct = 0
        conf = min(conf, 0.6)
    return {'rule_id': check['id'], 'section': check['section'], 'dimension': check['dimension'],
            'title': title, 'severity': sev, 'deduction': deduct, 'grade_clause': '',
            'page': page, 'doc': str(item.get('文书') or ''), 'evidence': evidence,
            'analysis': str(item.get('分析') or ''), 'suggestion': str(item.get('修改建议') or ''),
            'source': '内涵质控 + 工具核验', 'confidence': round(conf, 2), 'origin': 'llm'}


def _validate_output(text, check, pages):
    data = _parse_json(text)
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        return [], '模型输出必须是包含 findings 数组的合法 JSON 对象'
    out, invalid = [], []
    for i, item in enumerate(data['findings'], 1):
        if isinstance(item, dict) and item.get('有缺陷') is False:
            continue
        n = (_normalize(item, check, pages) if isinstance(item, dict)
             and isinstance(item.get('有缺陷', True), bool) else None)
        if n:
            out.append(n)
        else:
            invalid.append(str(i))
    error = ('第' + '、'.join(invalid) + '条缺陷格式不合规或原文依据无法唯一定位，未纳入评分'
             if invalid else '')
    return out, error


def _run_check(check, context, pages, max_rounds):
    case_tools.set_pages(pages)
    extra = ruledocs.combined_text(7000)
    rule_part = f"【院内补充规则】\n{extra}\n\n" if extra.strip() else ''
    user = (f"【质控任务】{check['name']}\n{check['task']}\n\n"
            f"{rule_part}【病例材料】\n{context}\n\n请先检索核验，再输出JSON。")
    messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': user}]
    tools = case_tools.tool_schemas()
    used, out = [], []
    error = '达到最大工具轮数未收敛'
    for rnd in range(max_rounds + 1):
        final = rnd == max_rounds
        if final:
            messages.append({'role': 'user', 'content': '工具轮次已用完。请基于已核实的连续原文输出最终JSON，不再调用工具。'})
        resp = llm.chat(messages, tools=None if final else tools, max_tokens=2400, temperature=0)
        msg = resp['choices'][0]['message']
        tcs = msg.get('tool_calls') or []
        if not tcs:
            out, error = _validate_output(msg.get('content'), check, pages)
            if not error:
                return {'check': check['name'], 'status': 'done', 'rounds': rnd + 1,
                        'tools': sorted(set(used)), 'findings': out, 'error': ''}
            if final:
                break
            messages.append({'role': 'assistant', 'content': msg.get('content') or ''})
            messages.append({'role': 'user', 'content': error + '。请重新检索并修正，输出完整JSON。'
                             '原文依据须逐字复制同一页至少15字连续文本，分析单独填写；不要将无法核验等同于无缺陷。'})
            continue
        if final:
            error = '最终回答仍请求工具，未获得可用JSON结果'
            break
        # 部分模型会返回非法/空的 function.arguments，直接回传会导致下一轮请求 400
        for tc in tcs:
            fn = tc.get('function') or {}
            args = fn.get('arguments')
            if args is not None:
                try:
                    json.loads(args or '{}')
                except Exception:
                    fn['arguments'] = '{}'
        messages.append({'role': 'assistant', 'content': msg.get('content') or '', 'tool_calls': tcs})
        for tc in tcs:
            name = tc['function']['name']
            try:
                args = json.loads(tc['function'].get('arguments') or '{}')
            except json.JSONDecodeError:
                args = {}
            used.append(name)
            result = case_tools.run_tool(name, args)
            messages.append({'role': 'tool', 'tool_call_id': tc['id'],
                             'content': json.dumps(result, ensure_ascii=False)[:4000]})
    return {'check': check['name'], 'status': 'error', 'rounds': max_rounds + 1,
            'tools': sorted(set(used)), 'findings': out, 'error': error}


def run(pages, seg, facts, progress=None):
    """返回 (findings, check_stats, error)。"""
    if not config.LLM_ENABLED:
        return [], [{'check': c['name'], 'status': 'skipped', 'error': '未配置模型API Key'} for c in CHECKS], ''
    context = extract.context_text(pages, seg, facts)
    findings, stats = [], []
    errors = []
    done = 0
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futs = {pool.submit(_run_check, c, context, pages, config.MAX_ROUNDS): c for c in CHECKS}
            for fut in as_completed(futs):
                d = done + 1
                name = futs[fut]['name']
                try:
                    r = fut.result()
                    stats.append({'check': r['check'], 'status': r['status'], 'rounds': r.get('rounds'),
                                  'tools': r.get('tools', []), 'error': r.get('error', '')})
                    findings.extend(r['findings'])
                    if r['status'] == 'error':
                        errors.append(f"{r['check']}：{r['error']}")
                except Exception as e:
                    stats.append({'check': name, 'status': 'error', 'error': f'{type(e).__name__}: {e}'})
                    errors.append(f'{name}：{type(e).__name__}: {e}')
                if progress:
                    progress(d, len(CHECKS), f'已完成 {d}/{len(CHECKS)} 个内涵质控点')
                done += 1
    except Exception as e:
        errors.append(f'{type(e).__name__}: {e}')
        traceback.print_exc()
    # 去重：同一标题保留置信度高者
    best = {}
    for f in findings:
        if re.search(r'(超时|超过\s*\d+\s*小时|时限不足)', f['title']):
            continue
        key = re.sub(r'[\s，,。；;]|\[存疑\]', '', f['title'])[:12]
        if key not in best or f['confidence'] > best[key]['confidence']:
            best[key] = f
    findings = sorted(best.values(), key=lambda x: (x['severity'] != '严重', -x['confidence']))
    return findings, stats, '；'.join(errors)
