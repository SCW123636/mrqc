"""评分定级：按住院病历质量评分表扣分，并按甲/乙/丙条款定级。"""
from . import config, rulereg


EVAL_DIMS = [
    ('completeness', '完整性', ['完整性']),
    ('standard', '规范性', ['规范性']),
    ('consistency', '逻辑一致性', ['一致性']),
    ('timeliness', '时效性', ['时限性']),
    ('clinical', '诊疗合理性', ['诊断依据', '诊断选择', '诊疗逻辑', '病历内涵']),
    ('medication', '用药安全', ['用药合理性']),
    ('insurance', '医保用药', ['医保用药']),
]


def _risk(items):
    if not items:
        return '通过'
    if any(x.get('severity') == '严重' for x in items):
        return '高风险'
    if any(x.get('severity') == '一般' for x in items):
        return '中风险'
    return '低风险'


def compute(findings):
    all_count = len(findings)
    findings = [f for f in findings if f.get('review_status') != 'rejected']
    ignored = all_count - len(findings)
    # 医保用药合规提示不计入病历质量分，单独统计并在评价维度中呈现
    ins_items = [f for f in findings if f.get('origin') == 'insurance']
    findings = [f for f in findings if f.get('origin') != 'insurance']
    veto_items = [f for f in findings if f.get('veto') and f.get('review_status') == 'confirmed']
    veto_count = len(veto_items)
    veto_ded = config.STANDARD['veto_deduction'] if veto_count else 0
    manual_items = [f for f in findings if '需人工核对' in (f.get('title') or '')
                    or float(f.get('confidence') or 1) <= 0.5]

    sections = []
    total_ded = 0
    for s in config.SECTIONS:
        items = [f for f in findings if f.get('section') == s['key'] and not f.get('veto')]
        ded = min(s['max'], round(sum(float(f.get('deduction') or 0) for f in items), 2))
        total_ded += ded
        sections.append({'key': s['key'], 'name': s['name'], 'max': s['max'],
                         'deduction': ded, 'score': round(s['max'] - ded, 2),
                         'count': len(items) + len([f for f in findings
                                                    if f.get('section') == s['key'] and f.get('veto')])})
    score = round(max(0, 100 - total_ded - veto_ded), 1)

    yi = [f for f in findings if f.get('grade_clause') == '乙']
    bing = [f for f in findings if f.get('grade_clause') == '丙']
    if score >= config.STANDARD['grade_a'] and not veto_count:
        grade = '甲级'
        reason = '无单项否决指标，且评分≥90分，按院内评分表（2021版）判定为甲级病历。'
    elif score >= config.STANDARD['grade_c']:
        grade = '乙级'
        reason = (f'评分{score}分（80–89.9分区间），判定为乙级病历。'
                  if not veto_count else
                  f'存在{veto_count}项单项否决指标，按院表合并扣10分且不得评为甲级；评分{score}分，判定为乙级病历。')
    else:
        grade = '丙级'
        reason = (f'评分{score}分（低于80分），判定为丙级病历。'
                  if not veto_count else
                  f'存在{veto_count}项单项否决指标，且评分{score}分（低于80分），判定为丙级病历。')

    dims = {}
    for f in findings:
        d = f.get('dimension') or '其他'
        dims.setdefault(d, {'name': d, 'count': 0, 'deduction': 0})
        dims[d]['count'] += 1
        dims[d]['deduction'] = round(dims[d]['deduction'] + float(f.get('deduction') or 0), 2)

    sev = {'严重': 0, '一般': 0, '轻微': 0}
    for f in findings:
        sev[f.get('severity', '一般')] = sev.get(f.get('severity', '一般'), 0) + 1

    risk = '高' if (grade == '丙级' or veto_count) else ('中' if score < 90 else '低')
    evaluations = []
    for key, name, dim_list in EVAL_DIMS:
        items = [f for f in (findings + ins_items) if (f.get('dimension') or '') in dim_list]
        evaluations.append({'key': key, 'name': name, 'risk': _risk(items), 'count': len(items),
                            'deduction': round(sum(float(f.get('deduction') or 0) for f in items), 2)})
    return {
        'score': score, 'grade': grade, 'grade_reason': reason, 'risk': risk,
        'deduction_total': round(total_ded + veto_ded, 2),
        'veto': {'count': veto_count, 'deduction': veto_ded,
                 'items': [{'title': f.get('title'), 'rule_id': f.get('rule_id')} for f in veto_items]},
        'sections': sections, 'evaluations': evaluations,
        'counts': {'total': len(findings), 'severe': sev['严重'], 'general': sev['一般'],
                   'minor': sev['轻微'], 'veto': veto_count, 'ignored': ignored,
                   'grade_yi': len(yi), 'grade_bing': len(bing), 'insurance': len(ins_items),
                   'manual_review': len(manual_items)},
        'dimensions': sorted(dims.values(), key=lambda x: -x['deduction']),
        'summary': (f'共发现 {len(findings)} 项缺陷，扣 {round(total_ded + veto_ded, 2)} 分，'
                    f'病历质量等级为{grade}。其中严重缺陷 {sev["严重"]} 项，'
                    f'单项否决 {veto_count} 项，乙级条款 {len(yi)} 项，丙级条款 {len(bing)} 项'
                    + (f'；医保用药合规提示 {len(ins_items)} 项（不计分）' if ins_items else '')
                    + (f'；需人工核对 {len(manual_items)} 项（不自动扣分）' if manual_items else '')
                    + (f'；已复核忽略 {ignored} 项，不计分。' if ignored else '。')),
        'standard': config.STANDARD,
    }


def rule_catalog():
    return rulereg.catalog_rows()
