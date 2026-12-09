"""医保用药合规核查：国家医保药品目录（2025年）+ 医保智能监管“两库”规则。

定位：输出医保支付合规提示，供医保办/临床复核；不使用医保违规直接扣减病历质量分，
因此 deduction 固定为 0，origin='insurance'，由评分模块单独列为“医保用药”维度。

规则依据：
- 国家医保局《医疗保障基金智能审核和监控规则库框架体系（1.0版）》
  药品政策限定类：药品限适应症、限儿童/新生儿、限二线使用、限工伤/生育保险等
  药品合理使用类：重复开药
- 《国家基本医疗保险、生育保险和工伤保险药品目录（2025年）》备注栏“限定支付范围”
- 上海执行口径：沪医保医管发〔2025〕40号，上海严格执行国家目录品种、备注和甲乙分类
  https://ybj.sh.gov.cn/qtwj/20260104/3d5b634c0163425aad9dabd9d3efae52.html
"""
import re

from . import inscatalog, rulereg, segment

DIMENSION = '医保用药'
SECTION = 'orders'
ORIGIN = 'insurance'

_UTILITY_DRUGS = ('氯化钠', '葡萄糖', '注射用水', '灭菌注射用水', '葡萄糖氯化钠', '人胰岛素')

# 临床词同义归并：目录备注用词 → 病历常见表述
_SYNONYMS = {
    '肝功能异常': ['肝功能不全', '肝功能异常', '肝损害', '肝损伤', '肝炎', '肝硬化', '转氨酶升高'],
    '肝功能不全': ['肝功能不全', '肝功能异常', '肝损害', '肝损伤'],
    '肾功能不全': ['肾功能不全', '肾功能异常', '肾损害', '肾损伤', '肾衰竭'],
    '药敏': ['药敏', '培养', '涂片', '耐药'],
    '多重耐药': ['多重耐药', '耐药', 'MDR', 'CRAB', 'CRE', 'MRSA'],
    '重症': ['重症', '危重', '脓毒', '休克', '病危', '抢救'],
    '反流性食管炎': ['反流性食管炎', '胃食管反流', 'GERD'],
    '幽门螺杆菌': ['幽门螺杆菌', 'HP'],
    '甲氧西林耐药阳性球菌': ['MRSA', '耐甲氧西林', '耐药葡萄球菌', '耐药阳性球菌'],
    '腹腔感染': ['腹腔感染', '腹膜炎', '胆道感染', '胰腺炎'],
    '医院获得性肺炎': ['医院获得性肺炎', '院内获得性肺炎', 'HAP', '呼吸机相关肺炎', 'VAP'],
    '卒中': ['卒中', '脑梗死', '脑梗塞', '脑血管意外'],
    '癫痫': ['癫痫', '惊厥'],
}
_SUFFIX = ('异常', '不全', '障碍', '损伤', '损害', '减退', '升高', '降低', '增高', '增多', '减少')
_SPLIT = re.compile(r'[；;。]|(?<=\d)[\.、]|\d+[\.、]')
_TOKEN_SPLIT = re.compile(r'[或和与及、，,/\s]|患者|使用|用于|联合|治疗|伴有|合并|明确|证据|支持|'
                          r'需要进行|需|经|的|等|及以上')


def _finding(rule_id, title, page, evidence, analysis, suggestion, source, confidence):
    return {'rule_id': rule_id, 'section': SECTION, 'dimension': DIMENSION, 'title': title,
            'severity': '轻微', 'deduction': 0, 'grade_clause': '', 'page': page, 'doc': '医嘱单',
            'evidence': evidence, 'analysis': analysis, 'suggestion': suggestion,
            'source': source, 'confidence': confidence, 'origin': ORIGIN,
            'comparisons': [], 'veto': False}


def _strip_note(note):
    return re.sub(r'^限[:：]?\s*', '', (note or '').strip())


def _segments(note):
    out = []
    for p in _SPLIT.split(_strip_note(note)):
        p = re.sub(r'[（(][^）)]{0,40}[）)]', '', p or '').strip(' ：:，,')
        p = re.sub(r'^(?:用于|使用于|用于治疗)', '', p).strip()
        if len(p) >= 2:
            out.append(p)
    return out


def _evidence_text(pages, seg, facts):
    parts = []
    d = facts.get('diagnoses') or {}
    parts += [x.get('name', '') for x in (d.get('list') or [])]
    parts += [x for x in (d.get('admission_list') or [])]
    parts.append(segment.text_of(pages, seg, '病程记录', 24000))
    parts.append(segment.text_of(pages, seg, '出院记录', 8000))
    parts.append(segment.text_of(pages, seg, '检验报告', 16000))
    return '\n'.join(parts)


def _lab_hit(name, limit, facts):
    vals = (facts.get('labs') or {}).get(name) or []
    for v in vals:
        try:
            if float(v.get('value')) >= limit:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _seg_supported(text, evidence, facts):
    """判断某条限定条件是否在病历中找到支持证据。"""
    age = (facts.get('patient') or {}).get('age_homepage')
    t = (text or '').strip()
    if not t:
        return True
    m = re.search(r'(\d+)\s*岁及以上', t)
    if m and isinstance(age, (int, float)):
        return age >= int(m.group(1))
    if '成人' in t and isinstance(age, (int, float)):
        return age >= 18
    # 检验数值限定，如“AST或ALT大于120U/L”
    nums = re.findall(r'(AST|ALT|丙氨酸氨基转移酶|天门冬氨酸氨基转移酶|白蛋白|总胆红素|肌酐)'
                      r'[^0-9]{0,10}(?:大于|>|≥)\s*(\d+)', t)
    if nums:
        alias = {'丙氨酸氨基转移酶': 'ALT', '天门冬氨酸氨基转移酶': 'AST'}
        for name, lim in nums:
            key = alias.get(name, name)
            if _lab_hit(key, float(lim), facts):
                return True
        return False
    # 关键词匹配（含同义表述）
    tokens = [x for x in _TOKEN_SPLIT.split(t) if len(x) >= 2]
    for tok in tokens:
        if tok in evidence:
            return True
        core = tok
        for suf in _SUFFIX:
            if core.endswith(suf) and len(core) - len(suf) >= 2:
                core = core[:-len(suf)]
                break
        if core in evidence:
            return True
        for key, syns in _SYNONYMS.items():
            if key in tok or tok in key:
                if any(s in evidence for s in syns):
                    return True
    return False


def _limited_supported(note, evidence, facts):
    segs = _segments(note)
    return any(_seg_supported(s, evidence, facts) for s in segs)


def _scan_orders(pages, seg):
    """在医嘱单中定位目录药品，返回按药名归并的命中。"""
    found = {}
    for no in segment.pages_of(seg, '医嘱单'):
        text = pages[no]
        for entry, alias, start, end in inscatalog.find_in_text(text):
            if not inscatalog.context_ok(text, start, end):
                continue
            key = inscatalog.core(entry.get('n', '')) or entry.get('n')
            ctx = re.sub(r'\s+', ' ', text[max(0, start - 25):min(len(text), end + 25)])
            item = found.setdefault(key, {'entries': [], 'pages': [], 'quote': '', 'contexts': []})
            if entry not in item['entries']:
                item['entries'].append(entry)
            if no not in item['pages']:
                item['pages'].append(no)
            item['contexts'].append(ctx)
            if not item['quote']:
                item['quote'] = ctx
    return found


def _materialize(found):
    out = []
    for key, item in found.items():
        entry = inscatalog.pick_entry(item['entries'], item['contexts'])
        if not entry:
            continue
        notes = []
        for e in item['entries']:
            n = (e.get('note') or '').strip()
            if n and n not in notes:
                notes.append(n)
        out.append({'name': entry.get('n'), 'core': key, 'form': entry.get('f') or '',
                    'class': entry.get('c') or '', 'note': '；'.join(notes),
                    'atc': entry.get('atc') or '', 'atcn': entry.get('atcn') or '',
                    'part': entry.get('p') or '', 'page': min(item['pages']),
                    'pages': sorted(item['pages']), 'quote': item['quote']})
    # 通用名被更具体药名包含时（如“谷胱甘肽”与“还原型谷胱甘肽”、“氨曲南”与
    # “注射用氨曲南阿维巴坦钠”），同一页只保留更具体的条目，避免重复计数
    drop = set()
    for a in out:
        for b in out:
            if a is b or not a['core'] or not b['core']:
                continue
            if a['core'] in b['core']:
                drop.add(id(a))
                break
    out = [x for x in out if id(x) not in drop]
    out.sort(key=lambda x: (x['page'], x['name'] or ''))
    return out


def _indication_finding(drug, evidence, facts):
    note = drug['note']
    if not _limited_supported(note, evidence, facts):
        return _finding('R-YB-02', f"医保限定支付范围与病历证据不符：{drug['name']}", drug['page'],
                        drug['quote'],
                        f"医嘱使用{drug['name']}（{drug['form'] or '未标注剂型'}，医保{drug['class']}类）。"
                        f"目录备注限定支付范围：“{note}”。在病历诊断、病程记录与检验结果中未检索到与该限定相符的证据。",
                        '核对该药品医保限定支付范围；如临床确需使用，补充相应诊断、检验或病程依据；'
                        '如不符合限定，按自费或调整方案处理。本条为医保支付合规提示，不计入病历质量分。',
                        '《国家基本医疗保险、生育保险和工伤保险药品目录（2025年）》备注栏；'
                        '两库规则 GZ10000101008000 药品限适应症', 0.55)


def _is_indication_note(note):
    n = _strip_note(note)
    if not n:
        return False
    policy_only = ('工伤', '生育保险', '儿童', '新生儿', '二线', '医疗机构级别', '门诊', '住院',
                   '支付天数', '支付疗程', '开药量', '协议期')
    if any(k in n for k in policy_only):
        return False
    return bool(re.search(r'[\u4e00-\u9fa5]{2,}', n))


def run(pages, seg, facts):
    """返回 (findings, summary)。目录缺失时安全跳过。"""
    meta = inscatalog.meta()
    summary = {'catalog': meta, 'stats': {}, 'matched': [], 'note': ''}
    if not meta.get('available'):
        summary['note'] = '未安装医保药品目录知识库，已跳过医保用药核查。'
        summary['stats'] = {'order_pages': len(segment.pages_of(seg, '医嘱单')),
                            'matched': 0, 'limited': 0}
        return [], summary
    if not segment.pages_of(seg, '医嘱单'):
        summary['note'] = '未识别到医嘱单，医保用药核查未执行。'
        summary['stats'] = {'order_pages': 0, 'matched': 0, 'limited': 0}
        return [], summary

    matched = _materialize(_scan_orders(pages, seg))
    evidence = _evidence_text(pages, seg, facts)
    age = (facts.get('patient') or {}).get('age_homepage')
    findings = []

    for d in matched:
        note = d['note']
        if not note:
            continue
        if '工伤' in note or '生育保险' in note:
            findings.append(_finding(
                'R-YB-04', f"药品限工伤/生育保险支付：{d['name']}", d['page'], d['quote'],
                f"目录备注：“{note}”。该药仅限工伤保险或生育保险基金支付，不属于基本医疗保险常规支付范围。",
                '核对该患者参保类型与用药指征；不符合工伤/生育保险支付范围时按自费处理。',
                '2025年医保药品目录备注栏；两库规则 药品限工伤保险/生育保险', 0.8))
            continue
        if '儿童' in note or '新生儿' in note:
            if isinstance(age, (int, float)) and age >= 18:
                findings.append(_finding(
                    'R-YB-03', f"限儿童/新生儿药品用于成人：{d['name']}", d['page'], d['quote'],
                    f"目录备注：“{note}”。病历记载患者年龄 {age} 岁，不属于儿童/新生儿适用范围。",
                    '核对该药医保限定人群；成人使用可能需自费或更换为成人适应症药品。',
                    '2025年医保药品目录备注栏；两库规则 药品限儿童使用/限新生儿使用', 0.8))
            continue
        if '二线' in note:
            findings.append(_finding(
                'R-YB-05', f"医保限二线用药，缺少一线治疗依据：{d['name']}", d['page'], d['quote'],
                f"目录备注：“{note}”。医保支付要求提供一线药品无效或不能耐受的证据。",
                '核对病程是否记录一线治疗失败或不耐受；如无依据，补充说明或调整用药。',
                '2025年医保药品目录备注栏；两库规则 GZ10000101005000 药品限二线使用', 0.5))
            continue
        if _is_indication_note(note):
            f = _indication_finding(d, evidence, facts)
            if f:
                findings.append(f)

    # 重复用药：同一ATC药理亚类、同一页医嘱（同期）使用两种及以上不同药品
    groups = {}
    for d in matched:
        atc = d.get('atc') or ''
        if len(atc) < 5:
            continue
        groups.setdefault((atc[:7], d['page']), []).append(d)
    for (atc, page), items in groups.items():
        names = []
        for x in items:
            if x['core'] in _UTILITY_DRUGS:
                continue
            if any(x['core'] and x['core'] in y['core'] and x is not y for y in items):
                continue
            if x['name'] not in names:
                names.append(x['name'])
        if len(names) < 2:
            continue
        a = items[0]
        comps = [{'label': f"第{x['page']}页 · {x['name']}", 'page': x['page'], 'quote': x['quote']}
                 for x in items[:4] if x['name'] in names]
        f = _finding('R-YB-06', f"疑似重复用药：{'、'.join(names[:3])}（同药理类别）", a['page'],
                     a['quote'],
                     f"同一页医嘱中，同一ATC药理亚类（{atc}，{a.get('atcn') or '未标注'}）下使用 "
                     f"{'、'.join(names)}，存在重复用药或联合用药依据不足风险，需核对是否同期使用。",
                     '核对联合用药指征、剂量与疗程，保留一种或补充联合用药依据。',
                     '2025年医保药品目录 ATC分类；两库规则 GZ10000301006000 重复开药', 0.5)
        f['comparisons'] = comps
        findings.append(f)

    findings = [f for f in findings if rulereg.is_enabled(f['rule_id'])]
    limited = [d for d in matched if d['note']]
    summary['matched'] = matched
    summary['stats'] = {'order_pages': len(segment.pages_of(seg, '医嘱单')),
                        'matched': len(matched), 'limited': len(limited),
                        'findings': len(findings)}
    summary['note'] = ('目录匹配基于医嘱单OCR文本，扫描件错字可能导致个别药品未匹配；'
                       '医保限定支付范围提示不计入病历质量分，需医保办/临床复核。')
    return findings, summary
