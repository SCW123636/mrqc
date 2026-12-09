"""形式质控：可判定的完整性、时限性、一致性、规范性规则。"""
import re
from . import rulereg, segment
from .extract import DT_RE, parse_dt


def _q(pages, page, kw, width=90):
    """截取原文证据片段。"""
    if page is None or page not in pages:
        return ''
    t = re.sub(r'[ \t\u3000]+', ' ', pages[page]).replace('\n', ' ')
    i = t.find(kw)
    if i < 0:
        return t[:width]
    return t[max(0, i - 12):i + width]


def _match_quote(pages, page, pattern):
    if page is None or page not in pages:
        return ''
    m = re.search(pattern, pages[page])
    return re.sub(r'\s+', ' ', m.group(0)) if m else ''


def _finding(rule_id, section, dimension, title, severity, deduction, grade_clause='',
             page=None, doc='', evidence='', analysis='', suggestion='', source='', confidence=0.95,
             comparisons=None, veto=False):
    return {'rule_id': rule_id, 'section': section, 'dimension': dimension, 'title': title,
            'severity': severity, 'deduction': deduction, 'grade_clause': grade_clause,
            'page': page, 'doc': doc, 'evidence': evidence, 'analysis': analysis,
            'suggestion': suggestion, 'source': source, 'confidence': confidence, 'origin': 'rule',
            'comparisons': comparisons or [], 'veto': veto}


def _sev(deduction, grade):
    if grade == '丙' or deduction >= 4:
        return '严重'
    if deduction >= 2:
        return '一般'
    return '轻微'


def _age_at(dob, dt):
    y, m, d = [int(x) for x in dob.split('-')]
    return dt.year - y - ((dt.month, dt.day) < (m, d))


def _doc_pages(seg, t):
    for d in seg['docs']:
        if d['type'] == t:
            return d['pages']
    return []


def _doc_label(seg, no):
    for d in seg['docs']:
        if no in d['pages']:
            return d['name']
    return '病历'


def _first_page(pages, *keywords):
    return next((no for no in sorted(pages) if any(k in pages[no] for k in keywords)), None)


def _labeled_time(text, labels):
    pattern = r'(?:' + '|'.join(labels) + r')[:：]?\s*' + DT_RE.pattern
    match = re.search(pattern, text)
    return (parse_dt(match.group(0)), match.group(0)) if match else (None, '')


def run(pages, seg, facts):
    f = []
    present = {d['type']: d for d in seg['docs']}
    home_p0 = (_doc_pages(seg, '病案首页') or [1])[0]
    diag = facts['diagnoses']
    timeline = facts['timeline']
    sig = facts['signatures']
    adm = (facts.get('admission_time') or {}).get('dt')
    dis = (facts.get('discharge_time') or {}).get('dt')
    all_text = '\n'.join(pages[no] for no in sorted(pages))

    # ---------------- 完整性（OCR未识别不等于缺失，统一转人工核对） ----------------
    if '入院记录' not in present:
        f.append(_finding('R-DOC-01', 'admission', '完整性', '未识别到入院记录（需人工核对）', '轻微', 0, '',
                          None, '入院记录', '全篇未检索到“入院记录”标题及内容',
                          '可能为漏扫、漏传或文书标题未被识别，当前证据不足以判定缺失；本条不自动计分。',
                          '核对归档目录和原件，确认缺失后再由质控人员处理。',
                          '《病历书写基本规范》·入院记录（需人工核对）', 0.4))
    if '病程记录' not in present:
        f.append(_finding('R-DOC-02', 'course', '完整性', '未识别到病程记录（需人工核对）', '轻微', 0, '',
                          None, '病程记录', '全篇未检索到病程记录',
                          '可能为漏归或标题识别失败，当前证据不足以判定缺失；本条不自动计分。',
                          '核对归档目录和原件，确认缺失后再由质控人员处理。',
                          '《病历书写基本规范》·病程记录（需人工核对）', 0.4))
    if '出院记录' not in present:
        f.append(_finding('R-DOC-03', 'discharge', '完整性', '未识别到出院记录（需人工核对）', '轻微', 0, '',
                          None, '出院记录', '全篇未检索到出院小结/出院记录',
                          '可能为漏扫、漏传或标题未被识别，当前证据不足以判定缺失；本条不自动计分。',
                          '核对归档目录和原件，确认缺失后再由质控人员处理。',
                          '《病历书写基本规范》·出院记录（需人工核对）', 0.4))
    if '病案首页' not in present:
        f.append(_finding('R-DOC-04', 'homepage', '完整性', '未识别到病案首页（需人工核对）', '轻微', 0, '',
                          None, '病案首页', '全篇未检索到住院病案首页',
                          '可能为漏扫、漏传或标题未被识别，当前证据不足以判定缺失；本条不自动计分。',
                          '核对归档目录和原件，确认缺失后再由质控人员处理。',
                          '《住院病案首页数据填写质量规范（暂行）》（需人工核对）', 0.4))
    if '医嘱单' not in present:
        f.append(_finding('R-DOC-05', 'orders', '完整性', '未识别到医嘱单（需人工核对）', '轻微', 0, '',
                          None, '医嘱单', '全篇未检索到长期/临时医嘱单',
                          '可能为漏归或标题识别失败，当前证据不足以判定缺失；本条不自动计分。',
                          '核对归档目录和原件，确认缺失后再由质控人员处理。',
                          '《病历书写基本规范》·医嘱单（需人工核对）', 0.4))
    if '知情同意' not in present and any(k in facts['keywords'] and facts['keywords'][k]
                                         for k in ['输血', '股静脉穿刺置管术']):
        f.append(_finding('R-DOC-06', 'consent', '完整性', '知情同意文书未识别（需人工核对）', '轻微', 0, '',
                          None, '知情同意', '病历中存在输血/有创操作记录，但未识别到知情同意书',
                          '可能为漏归或标题识别失败，当前证据不足以判定缺失；本条不自动计分。',
                          '核对输血/有创操作对应的知情同意书及签署原件。',
                          '《病历书写基本规范》·知情同意（需人工核对）', 0.4))

    crisis_pages = [no for no in sorted(pages) if '危急值' in pages[no]]
    if crisis_pages:
        crisis_text = '\n'.join(pages[no] for no in crisis_pages)
        if not re.search(r'(?:处置措施|处理措施|临床处置|已通知|通知医师|复查|复检)[:：]\s*\S', crisis_text):
            f.append(_finding('R-DOC-07', 'course', '完整性',
                              '危急值处理记录未识别（需人工核对）', '轻微', 0, '',
                              crisis_pages[0], '检验报告/病程记录', _q(pages, crisis_pages[0], '危急值', 120),
                              '已识别到危急值报告，但未识别到明确的处置、通知或复查记录；可能为记录位置分散或OCR漏识，本条不自动计分。',
                              '核对危急值报告、临床通知时间、处置措施及效果观察，确认缺失后由质控人员处理。',
                              '院内病历质量检查评分规则（2021版配置稿）·危急值处理（需人工确认）', 0.4))

    death_pages = [no for no in sorted(pages) if '死亡记录' in pages[no]]
    discussion_pages = [no for no in sorted(pages) if '死亡病例讨论' in pages[no]]
    if death_pages and not discussion_pages:
        f.append(_finding('R-DOC-08', 'course', '完整性',
                          '死亡病例讨论记录未识别（需人工核对）', '轻微', 0, '',
                          death_pages[0], '死亡病例讨论', _q(pages, death_pages[0], '死亡记录', 120),
                          '已识别到死亡记录，但全篇未识别到死亡病例讨论；可能为漏归或标题识别失败，本条不自动计分。',
                          '核对死亡病例讨论记录及其完成时间，确认缺失后由质控人员处理。',
                          '院内病历质量检查评分规则（2021版配置稿）·死亡病例讨论（需人工确认）', 0.4))

    # ---------------- 时限性 ----------------
    if timeline.get('first_course'):
        fc = timeline['first_course']
        if fc.get('hours') is not None and fc['hours'] > 8:
            f.append(_finding('R-TIME-02', 'course', '时限性', '首次病程记录超过入院8小时', '严重', 5, '',
                              fc['page'], '病程记录', _q(pages, fc['page'], '首次病程'),
                              f"首次病程记录时间 {fc['dt']:%Y-%m-%d %H:%M}，距入院 {fc['hours']:.2f} 小时，超过8小时。",
                              '按规定时限补记并说明原因，后续加强时限管理。',
                              '院内病历质量检查评分规则（2021版配置）·首次病程记录8小时'))
    if timeline.get('attending_first'):
        a = timeline['attending_first']
        if a.get('hours') is not None and a['hours'] > 48:
            f.append(_finding('R-TIME-03', 'course', '时限性', '主治医师首次查房超过48小时', '严重', 5, '',
                              a['page'], '病程记录', _q(pages, a['page'], '主治医师首次查房'),
                              f"主治医师首次查房时间 {a['dt']:%Y-%m-%d %H:%M}，距入院 {a['hours']:.2f} 小时，超过48小时。",
                              '按规定时限完成上级医师首次查房并记录。',
                              '院内病历质量检查评分规则（2021版配置）·主治以上首次查房48小时'))
    if timeline.get('director_first'):
        d = timeline['director_first']
        if d.get('hours') is not None and d['hours'] > 72:
            f.append(_finding('R-TIME-04', 'course', '时限性', '科主任/副高首次查房超过72小时', '一般', 3, '',
                              d['page'], '病程记录', _q(pages, d['page'], '主任医师首次查房'),
                              f"科主任/副高首次查房时间 {d['dt']:%Y-%m-%d %H:%M}，距入院 {d['hours']:.2f} 小时，超过72小时。",
                              '按规定时限完成科主任或副高及以上医师首次查房。',
                              '院内时限要求·副高及以上首次查房72小时'))

    discharge_pages = _doc_pages(seg, '出院记录')
    if dis and discharge_pages:
        discharge_text = '\n'.join(pages[no] for no in discharge_pages)
        recorded, raw = _labeled_time(discharge_text, ['记录时间', '书写时间', '完成时间'])
        if recorded:
            hours = (recorded - dis).total_seconds() / 3600
            if hours > 24:
                f.append(_finding('R-TIME-09', 'discharge', '时限性',
                                  '出院记录超过出院24小时完成（需人工确认）', '轻微', 0, '',
                                  discharge_pages[0], '出院记录', raw,
                                  f'出院时间 {dis:%Y-%m-%d %H:%M}，出院记录完成时间 {recorded:%Y-%m-%d %H:%M}，'
                                  f'间隔 {hours:.1f} 小时，超过24小时。该事项涉及单项否决，须人工核对原件及院方正式条款后确认，本条不自动计分。',
                                  '核对出院记录实际完成时间、出院登记时间及院方正式评分条款。',
                                  '院内病历质量检查评分规则（2021版配置稿）·出院记录时限（需人工确认）', 0.6))

    rescue_pages = [no for no in sorted(pages) if '抢救记录' in pages[no]]
    if rescue_pages:
        rescue_text = '\n'.join(pages[no] for no in rescue_pages)
        ended, _ = _labeled_time(rescue_text, ['抢救结束时间', '抢救终止时间'])
        recorded, raw = _labeled_time(rescue_text, ['记录时间', '书写时间', '补记时间'])
        if ended and recorded:
            hours = (recorded - ended).total_seconds() / 3600
            if hours > 6:
                f.append(_finding('R-TIME-10', 'course', '时限性',
                                  '抢救记录超过抢救结束6小时完成（需人工确认）', '轻微', 0, '',
                                  rescue_pages[0], '抢救记录', raw,
                                  f'抢救结束时间 {ended:%Y-%m-%d %H:%M}，记录时间 {recorded:%Y-%m-%d %H:%M}，'
                                  f'间隔 {hours:.1f} 小时，超过6小时。该事项涉及单项否决，须人工确认，本条不自动计分。',
                                  '核对抢救结束与记录时间，确认是否属于规范允许的补记情形及院方正式条款。',
                                  '院内病历质量检查评分规则（2021版配置稿）·抢救记录时限（需人工确认）', 0.6))

    if death_pages and discussion_pages:
        death_text = '\n'.join(pages[no] for no in death_pages)
        discussion_text = '\n'.join(pages[no] for no in discussion_pages)
        death_dt, _ = _labeled_time(death_text, ['死亡时间'])
        discussion_dt, raw = _labeled_time(discussion_text, ['讨论时间', '记录时间', '完成时间'])
        if death_dt and discussion_dt:
            days = (discussion_dt - death_dt).total_seconds() / 86400
            if days > 7:
                f.append(_finding('R-TIME-11', 'course', '时限性',
                                  '死亡病例讨论超过死亡1周完成（需人工确认）', '轻微', 0, '',
                                  discussion_pages[0], '死亡病例讨论', raw,
                                  f'死亡时间 {death_dt:%Y-%m-%d %H:%M}，讨论时间 {discussion_dt:%Y-%m-%d %H:%M}，'
                                  f'间隔 {days:.1f} 天，超过1周。该事项涉及单项否决，须人工确认，本条不自动计分。',
                                  '核对死亡时间、讨论记录时间及院方正式评分条款。',
                                  '院内病历质量检查评分规则（2021版配置稿）·死亡病例讨论时限（需人工确认）', 0.6))

    if adm and dis:
        stay_hours = (dis - adm).total_seconds() / 3600
        if stay_hours >= 72 and not re.search(r'病情沟通|沟通谈话|谈话记录|医患沟通', all_text):
            f.append(_finding('R-TIME-12', 'consent', '时限性',
                              '入院72小时内病情沟通记录未识别（需人工核对）', '轻微', 0, '',
                              _doc_pages(seg, '入院记录')[0] if _doc_pages(seg, '入院记录') else None,
                              '知情同意/病程记录', '',
                              '住院时间已超过72小时，但未识别到病情沟通或谈话记录；可能为标题差异、记录位置分散或OCR漏识，本条不自动计分。',
                              '核对入院72小时内病情沟通谈话记录及患方确认情况。',
                              '院内病历质量检查评分规则（2021版配置稿）·病情沟通谈话（需人工核对）', 0.4))

    # ---------------- 一致性 ----------------
    p = facts['patient']
    if p.get('dob') and adm and p.get('age_homepage'):
        real_age = _age_at(p['dob'], adm)
        if abs(real_age - p['age_homepage']) >= 1:
            others = [a for a in p.get('ages', []) if a['value'] == real_age][:3]
            ev = f"首页记载年龄 {p['age_homepage']} 岁；出生日期 {p['dob']}，入院日期 {adm:%Y-%m-%d}，按周岁计算应为 {real_age} 岁。"
            comps = [
                {'label': '病案首页 · 年龄', 'page': home_p0,
                 'quote': _match_quote(pages, home_p0, r'年龄\s*\d{1,3}\s*岁') or f"年龄{p['age_homepage']}岁"},
                {'label': '病案首页 · 出生日期', 'page': home_p0,
                 'quote': _match_quote(pages, home_p0, r'出生日期\s*\d{4}年\d{1,2}月\d{1,2}日') or p['dob']},
            ]
            if others:
                ev += ' 出院记录/入院记录等文书亦记载 ' + '、'.join(f"第{a['page']}页 {a['value']}岁" for a in others) + '。'
                comps.append({'label': f"第{others[0]['page']}页 · 年龄", 'page': others[0]['page'],
                              'quote': _match_quote(pages, others[0]['page'], r'年龄\s*[：:]?\s*\d{1,3}\s*岁') or f"年龄{real_age}岁"})
            f.append(_finding('R-CONS-01', 'homepage', '一致性', '病案首页年龄与出生日期不符', '一般', 2,
                              '', home_p0, '病案首页', f"首页记载年龄 {p['age_homepage']} 岁，出生日期 {p['dob']}。",
                              ev, '核对患者身份信息，按出生日期更正首页年龄，并同步检查其他文书。',
                              '《住院病案首页数据填写质量规范（暂行）》第二章', comparisons=comps))

    mentions = (facts.get('admission_time') or {}).get('mentions') or []
    distinct = {}
    for m in mentions:
        distinct.setdefault(m['dt'], []).append(m)
    if len(distinct) > 1:
        items = sorted(distinct.items())
        ev = '；'.join(f"第{ms[0]['page']}页 {dt:%Y-%m-%d %H:%M}" for dt, ms in items)
        comps = []
        for dt, ms in items:
            m0 = ms[0]
            comps.append({'label': f"{_doc_label(seg, m0['page'])} · {dt:%Y-%m-%d %H:%M}",
                          'page': m0['page'], 'quote': m0.get('raw') or _q(pages, m0['page'], '入院', 40)})
        f.append(_finding('R-CONS-02', 'homepage', '一致性', '入院时间在不同文书中不一致', '轻微', 1,
                          '', items[0][1][0]['page'], '病案首页/出院记录/入院记录', ev,
                          '入院时间是时限性质控的基准，多文书不一致会导致时限判断失真。',
                          '以HIS入出院登记为准统一更正各文书时间。', '《病历书写基本规范》入院记录要求',
                          comparisons=comps))

    hf = facts.get('heart_function') or []
    norms = {x['norm'] for x in hf}
    if 'II级' in norms and 'II-III级' in norms:
        a = next(x for x in hf if x['norm'] == 'II级')
        b = next(x for x in hf if x['norm'] == 'II-III级')
        comps = [
            {'label': f"第{a['page']}页 · 病案首页/出院记录", 'page': a['page'],
             'quote': re.sub(r'\s+', ' ', a['raw'])},
            {'label': f"第{b['page']}页 · 入院记录/病程记录", 'page': b['page'],
             'quote': re.sub(r'\s+', ' ', b['raw'])},
        ]
        f.append(_finding('R-CONS-03', 'homepage', '一致性', '心功能NYHA分级前后不一致', '一般', 2,
                          '', a['page'], '病案首页/出院记录/入院记录',
                          f"第{a['page']}页记载“{comps[0]['quote']}”；第{b['page']}页记载“{comps[1]['quote']}”。",
                          '同一患者心功能分级在首页、出院记录与入院记录/病程记录中表述不一致。',
                          '核对首次病程与查房记录，统一心功能分级并与主要诊断编码保持一致。',
                          '《住院病案首页数据填写质量规范（暂行）》', comparisons=comps))

    if diag.get('primary') and diag.get('list'):
        names = [re.sub(r'[\s（）()]', '', d['name']) for d in diag['list']]
        pn = re.sub(r'[\s（）()]', '', diag['primary'])
        if not any(pn in n or n in pn for n in names):
            f.append(_finding('R-CONS-04', 'homepage', '一致性', '首页主要诊断与出院诊断不一致', '一般', 2,
                              '', home_p0, '病案首页', f"首页主要诊断“{diag['primary']}”，出院诊断列表中未见对应诊断。",
                              '主要诊断应在出院诊断中完整体现。', '核对并统一主要诊断。',
                              '《住院病案首页数据填写质量规范（暂行）》第十条'))

    # ---------------- 签名（手写签名OCR无法可靠识别，统一转人工核对） ----------------
    adm_pages = _doc_pages(seg, '入院记录')
    if sig.get('upper_missing'):
        pg = adm_pages[-1] if adm_pages else None
        f.append(_finding('R-SIGN-01', 'admission', '完整性',
                          '入院记录上级医师签名未识别（需人工核对）', '轻微', 0, '',
                          pg, '入院记录', _q(pages, pg, '上级医师签名'),
                          '“上级医师签名”栏OCR未识别出文字，可能为手写签名或扫描模糊；本条不自动计分。',
                          '核对原件该栏是否已由上级医师手写签名并注明日期；确认缺失再人工扣分。',
                          '《病历书写基本规范》第三章（签名项需人工核对）', 0.4))
    if not sig.get('admission_signed'):
        pg = adm_pages[-1] if adm_pages else None
        f.append(_finding('R-SIGN-02', 'admission', '完整性',
                          '入院记录医师签名未识别（需人工核对）', '轻微', 0, '',
                          pg, '入院记录', '未识别到入院记录医师签名文字。',
                          '手写签名或扫描件签名常无法被OCR识别；本条不自动判定缺失、不计分。',
                          '核对原件医师签名栏，确认是否已签名。',
                          '《病历书写基本规范》第三章（签名项需人工核对）', 0.4))
    if not sig.get('discharge_signed'):
        dp = _doc_pages(seg, '出院记录')
        f.append(_finding('R-SIGN-03', 'discharge', '完整性',
                          '出院记录医师签名未识别（需人工核对）', '轻微', 0, '',
                          dp[-1] if dp else None, '出院记录', '未识别到出院记录医师签名文字。',
                          '手写签名或扫描件签名常无法被OCR识别；本条不自动判定缺失、不计分。',
                          '核对原件出院记录医师签名栏。',
                          '《病历书写基本规范》第四章（签名项需人工核对）', 0.4))

    # ---------------- 知情同意签署（手写签名OCR无法识别，转人工核对，不自动计分） ----------------
    for no in sorted(pages):
        if '深静脉穿刺知情同意书' in pages[no]:
            t = pages[no]
            m = re.search(r'患者或.{0,6}委托人签名[:：]?\s*(?:\n|受委托人|医师签名)', t)
            if m:
                f.append(_finding('R-CONSENT-01', 'consent', '完整性',
                                  '知情同意书患方签名未识别（需人工核对）', '轻微', 0, '',
                                  no, '知情同意书', _q(pages, no, '患者或患者委托人签名'),
                                  '该栏为手写签名时，OCR通常无法识别出文字，不能据此判定为“未签名”。'
                                  '本条不自动计分，需核对原件签名栏。',
                                  '请核对原件第%d页“患者或患者委托人签名”栏：如有签名则确认无误；'
                                  '如确为空缺，请按院表单项否决人工处理。' % no,
                                  '院内病历质量检查评分规则（2021版配置）·知情同意书（签名项需人工核对）', 0.4))
                break

    # ---------------- 知情同意替代方案（院表：无替代方案扣2分） ----------------
    consent_text = segment.text_of(pages, seg, '知情同意')
    if consent_text:
        has_alt = any(k in consent_text for k in ('替代方案', '替代医疗方案', '其他治疗方案', '备选方案'))
        if not has_alt:
            cp = _doc_pages(seg, '知情同意')
            f.append(_finding('R-CONSENT-02', 'consent', '规范性',
                              '知情同意书替代方案未识别（需人工核对）', '轻微', 0, '',
                              cp[0] if cp else None, '知情同意书', _q(pages, cp[0] if cp else None, '知情同意', 120),
                              '院表要求手术、麻醉、输血、特殊检查、特殊治疗等知情同意告知内容中应有替代方案说明；未检索到相关表述不能直接判定缺失，本条不自动计分。',
                              '核对原件告知内容是否包含替代方案及利弊说明，确认缺失后再由质控人员处理。',
                              '院内病历质量检查评分规则（2021版配置）·知情同意书（需人工核对）', 0.4))

    # ---------------- 编码规范性 ----------------
    if diag.get('list'):
        primary = next((d for d in diag['list'] if d.get('primary')), diag['list'][0])
        if not primary.get('code'):
            f.append(_finding('R-CODE-01', 'homepage', '规范性', '主要诊断编码待核实', '轻微', 0, '',
                              primary.get('page'), '病案首页', f"主要诊断“{primary['name']}”未匹配到编码库条目。",
                              '当前ICD知识库仅覆盖演示数据，未命中不能判定诊断或编码错误；本条不自动计分。',
                              '使用院内全量ICD-10临床版/医保版核对主要诊断编码，并由编码人员复核。',
                              '国家临床版ICD-10编码规则（知识库覆盖不足，需人工核对）', 0.4))
        for d in diag['list']:
            code = d.get('code')
            if not code:
                continue
            from .extract import ICD
            info = ICD.get(code, {})
            note = info.get('note', '')
            code_page = next((n for n in sorted(pages) if code in pages[n]), d.get('page'))
            if '规范应编' in note:
                f.append(_finding('R-CODE-02', 'homepage', '规范性', f"诊断编码不规范：{d['name']}", '一般', 1,
                                  '', code_page, '病案首页', f"{d['name']} 编码 {code}：{info.get('std', '')}。{note}",
                                  note, '按ICD-10编码规则调整编码，必要时附原发病编码。',
                                  '院内病历质量检查评分规则（2021版配置）·其他诊断编码', 0.9))
            elif '需核实' in note or '偏重' in note:
                f.append(_finding('R-CODE-03', 'homepage', '规范性', f"诊断编码与病情严重度需核实：{d['name']}", '轻微', 0.5,
                                  '', code_page, '病案首页', f"{d['name']} 编码 {code}：{note}",
                                  '编码名称与临床诊断表述存在严重度差异，需结合病程核实。',
                                  '核对肝功能等指标，确认是否达到编码所指严重程度；未达到者改用更匹配编码。',
                                  '院内病历质量检查评分规则（2021版配置）·诊断编码', 0.75))

    # ---------------- 其他（院表：主诉原则不用诊断名称、简明扼要） ----------------
    adm_text = '\n'.join(pages[n] for n in adm_pages)
    m = re.search(r'主诉[:：]?\s*([^\n]{2,40})', adm_text)
    if m:
        complaint = re.sub(r'\s', '', m.group(1))
        used = [d['name'] for d in (diag.get('list') or [])
                if len(d['name']) >= 3 and re.sub(r'[\s（）()]', '', d['name']) in complaint]
        if used:
            f.append(_finding('R-QUAL-01', 'admission', '规范性', '主诉使用诊断名称', '轻微', 1, '',
                              adm_pages[0] if adm_pages else None, '入院记录', m.group(0),
                              f'主诉中出现诊断名称“{used[0]}”。院表要求主诉简明扼要、能导出第一诊断，原则上不使用诊断名称。',
                              '改写为主症+持续时间，例如“咳嗽咳痰3天”，诊断名称放在初步诊断中。',
                              '院内病历质量检查评分规则（2021版配置）·主诉'))
        if len(complaint) > 20:
            f.append(_finding('R-QUAL-02', 'admission', '规范性', '主诉超过20字', '轻微', 0.5, '',
                              adm_pages[0] if adm_pages else None, '入院记录', m.group(0),
                              '主诉应简明扼要，一般不超过20字，并能导出第一诊断。',
                              '精炼主诉为症状+持续时间。',
                              '院内病历质量检查评分规则（2021版配置）·主诉'))

    # 首页完成时限：仅使用可识别到时分秒的实际完成时间，质控日期不能精确到小时
    home_text = '\n'.join(pages[n] for n in _doc_pages(seg, '病案首页'))
    completed = re.search(r'(?:病案首页|首页|编码)?(?:完成|质控)时间[:：]?\s*' + DT_RE.pattern, home_text)
    qc_date = re.search(r'质控日期[:：]?\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', home_text)
    if completed and dis:
        completed_dt = parse_dt(completed.group(0))
        if completed_dt:
            hours = (completed_dt - dis).total_seconds() / 3600
            if hours > 24:
                f.append(_finding('R-TIME-05', 'homepage', '时限性', '病案首页超过出院24小时完成', '一般', 5, '',
                                  _doc_pages(seg, '病案首页')[-1], '病案首页', completed.group(0),
                                  f'首页完成时间 {completed_dt:%Y-%m-%d %H:%M}，距出院时间 {hours:.1f} 小时，超过24小时。',
                                  '核对实际完成时间，按规定在患者出院后24小时内完成病案首页。',
                                  '院内病历质量检查评分规则（2021版配置稿）·病案首页', 0.95))
        else:
            f.append(_finding('R-TIME-05', 'homepage', '时限性', '首页完成时间需人工核对', '轻微', 0, '',
                              _doc_pages(seg, '病案首页')[-1], '病案首页', completed.group(0),
                              '完成时间无法解析，不能据此判断是否超过24小时。',
                              '核对首页系统中的实际完成时间。',
                              '院内病历质量检查评分规则（2021版配置稿）·病案首页', 0.4))
    else:
        f.append(_finding('R-TIME-05', 'homepage', '时限性', '首页完成时间未识别（需人工核对）', '轻微', 0, '',
                          _doc_pages(seg, '病案首页')[-1] if _doc_pages(seg, '病案首页') else None,
                          '病案首页', qc_date.group(0) if qc_date else '',
                          '质控日期仅精确到日，不能用于计算出院后是否超过24小时；本条不自动计分。',
                          '核对首页系统中的实际完成时间及出院时间。',
                          '院内病历质量检查评分规则（2021版配置稿）·病案首页', 0.4))

    # ---------------- 围手术期 ----------------
    if '手术记录' in present:
        sp = _doc_pages(seg, '手术记录')
        s_text = '\n'.join(pages[n] for n in sp)
        all_text = '\n'.join(pages[n] for n in sorted(pages))
        first = sp[0] if sp else None
        if not any(k in all_text for k in ('术前小结', '术前讨论')):
            f.append(_finding('R-SURG-01', 'surgery', '完整性',
                              '术前小结/术前讨论未识别（需人工核对）', '轻微', 0, '',
                              first, '手术相关记录', _q(pages, first, '手术记录'),
                              '病案中存在手术相关记录，但全篇未识别到术前小结或术前讨论；可能为漏归或标题识别失败，本条不自动计分。',
                              '核对术前小结、术前讨论及主刀查房记录，确认缺失后再由质控人员处理。',
                              '院内病历质量检查评分规则（2021版配置）·围手术期记录（需人工核对）', 0.4))
        if '麻醉记录' not in all_text:
            f.append(_finding('R-SURG-02', 'surgery', '完整性',
                              '麻醉记录未识别（需人工核对）', '轻微', 0, '',
                              first, '手术相关记录', _q(pages, first, '手术记录'),
                              '手术记录中存在麻醉相关表述，但未识别到麻醉记录；可能为漏归或标题识别失败，本条不自动计分。',
                              '核对麻醉术前访视、麻醉记录及麻醉术后访视，确认缺失后再处理。',
                              '《病历书写基本规范》·麻醉记录（需人工核对）', 0.4))
        if not any(k in all_text for k in ('手术安全核查', '安全核查表')):
            f.append(_finding('R-SURG-03', 'surgery', '完整性',
                              '手术安全核查记录未识别（需人工核对）', '轻微', 0, '',
                              first, '手术相关记录', _q(pages, first, '手术记录'),
                              '未识别到手术安全核查表或记录；可能为记录位置分散或OCR漏识，本条不自动计分。',
                              '核对手术安全核查表及三方签字，确认缺失后再由质控人员处理。',
                              '《医疗质量安全核心制度要点》·手术安全核查制度（需人工核对）', 0.4))
        surg_dt = None
        m = re.search(r'手术(?:日期|时间)[:：]?\s*' + DT_RE.pattern, s_text)
        if m:
            surg_dt = parse_dt(m.group(0))
        if surg_dt:
            tail = s_text[m.end():]
            m2 = re.search(r'(?:记录时间|书写时间|记录日期)[:：]?\s*' + DT_RE.pattern, tail)
            rec_dt = parse_dt(m2.group(0)) if m2 else None
            if rec_dt:
                hrs = (rec_dt - surg_dt).total_seconds() / 3600
                if hrs > 24:
                    f.append(_finding('R-TIME-07', 'surgery', '时限性', '手术记录超过术后24小时完成', '一般', 5, '',
                                      sp[0], '手术相关记录', m2.group(0),
                                      f'手术时间 {surg_dt:%Y-%m-%d %H:%M}，记录时间 {rec_dt:%Y-%m-%d %H:%M}，'
                                      f'间隔 {hrs:.1f} 小时，超过24小时。',
                                      '手术记录应在术后24小时内完成。',
                                      '院内病历质量检查评分规则（2021版配置）·手术记录时限'))
            post = None
            for no in _doc_pages(seg, '病程记录'):
                mm = re.search(r'(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?[\sT]*\d{1,2}[时:：]\d{1,2}分?)'
                               r'[\s\S]{0,40}术后', pages[no]) or \
                     re.search(r'术后[\s\S]{0,40}?(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?[\sT]*'
                               r'\d{1,2}[时:：]\d{1,2}分?)', pages[no])
                if mm:
                    post = {'dt': parse_dt(mm.group(1)), 'page': no}
                    break
            if post and post['dt']:
                hrs2 = (post['dt'] - surg_dt).total_seconds() / 3600
                f.append(_finding('R-SURG-04', 'surgery', '时限性', '术后首次病程记录时机需人工核对', '轻微', 0, '',
                                  post['page'], '病程记录', _q(pages, post['page'], '术后'),
                                  f'手术时间 {surg_dt:%Y-%m-%d %H:%M}，术后首次病程记录时间 '
                                  f'{post["dt"]:%Y-%m-%d %H:%M}，间隔 {hrs2:.2f} 小时。规范要求及时完成，'
                                  '不能简单以24小时作为合格线；本条不自动计分。',
                                  '核对术后首次病程是否及时完成，并由临床质控人员判断。',
                                  '《病历书写基本规范》·术后首次病程记录（需人工核对）', 0.5))
            else:
                f.append(_finding('R-SURG-04', 'surgery', '时限性', '未识别到术后首次病程记录（需人工核对）', '轻微', 0, '',
                                  sp[0], '手术相关记录', _q(pages, sp[0], '手术记录'),
                                  '手术记录存在，但未识别到术后首次病程记录；可能为标题或时间识别失败，本条不自动计分。',
                                  '核对术后首次病程记录并及时补齐。',
                                  '《病历书写基本规范》·术后首次病程记录（需人工核对）', 0.4))

    # ---------------- 会诊 ----------------
    if '会诊记录' in present:
        cp = _doc_pages(seg, '会诊记录')
        c_text = '\n'.join(pages[n] for n in cp)
        applied = re.search(r'(?:申请时间|申请日期)[:：]?\s*' + DT_RE.pattern, c_text)
        consulted = re.search(r'(?:会诊时间|会诊日期|完成时间)[:：]?\s*' + DT_RE.pattern, c_text)
        if applied and consulted:
            a_dt, c_dt = parse_dt(applied.group(0)), parse_dt(consulted.group(0))
            if a_dt and c_dt:
                hrs = (c_dt - a_dt).total_seconds() / 3600
                if hrs > 24:
                    f.append(_finding('R-TIME-08', 'consult', '时限性', '普通会诊超过24小时完成', '一般', 2, '',
                                      cp[0], '会诊记录', applied.group(0),
                                      f'会诊申请时间 {a_dt:%Y-%m-%d %H:%M}，会诊完成时间 {c_dt:%Y-%m-%d %H:%M}，'
                                      f'间隔 {hrs:.1f} 小时，超过24小时。',
                                      '普通会诊应按24小时完成口径核查；急会诊另按10分钟到场等要求处理。',
                                      '《医疗质量安全核心制度落实情况监测指标（2025）》·会诊完成时限', 0.95))
        if not re.search(r'(?:会诊)?医师签名[:：]?\s*[\u4e00-\u9fa5]{2,4}', c_text):
            f.append(_finding('R-CONSULT-01', 'consult', '完整性',
                              '会诊医师签名未识别（需人工核对）', '轻微', 0, '',
                              cp[0], '会诊记录', _q(pages, cp[0], '会诊'),
                              '会诊记录未识别到会诊医师签名文字，可能为手写签名；本条不自动计分。',
                              '核对原件会诊医师签名栏；确认缺失再人工处理。',
                              '《病历书写基本规范》·会诊记录（签名项需人工核对）', 0.4))
    else:
        course_text_all = segment.text_of(pages, seg, '病程记录')
        if re.search(r'(?:请|拟请|申请)[\u4e00-\u9fa5]{0,8}科?会诊', course_text_all):
            f.append(_finding('R-CONSULT-02', 'consult', '完整性', '病程提示会诊但未见会诊记录（需人工核对）', '轻微', 0, '',
                              None, '会诊记录', '',
                              '病程记录中出现请会诊/申请会诊表述，但全篇未识别到会诊记录；可能为未执行或漏归，本条不自动计分。',
                              '核实会诊是否实际执行；已执行的补归会诊记录。',
                              '《医疗质量安全核心制度落实情况监测指标（2025）》·会诊记录（需人工核对）', 0.5))

    # ---------------- 入院记录24小时时限 ----------------
    if adm and '入院记录' in present:
        a_pages = _doc_pages(seg, '入院记录')
        a_text = '\n'.join(pages[n] for n in a_pages)
        m = re.search(r'(?:记录时间|书写时间|采集时间)[:：]?\s*' + DT_RE.pattern, a_text)
        if m:
            rec_dt = parse_dt(m.group(0))
            if rec_dt:
                hrs = (rec_dt - adm).total_seconds() / 3600
                if hrs > 24:
                    f.append(_finding('R-TIME-06', 'admission', '时限性', '入院记录超过入院24小时完成', '一般', 5, '',
                                      a_pages[0] if a_pages else None, '入院记录', m.group(0),
                                      f'入院时间 {adm:%Y-%m-%d %H:%M}，入院记录书写时间 {rec_dt:%Y-%m-%d %H:%M}，'
                                      f'间隔 {hrs:.1f} 小时，超过24小时。',
                                      '入院记录应在患者入院后24小时内完成。',
                                      '院内病历质量检查评分规则（2021版配置）·入院记录时限'))

    # 停用规则只改 data/rules/registry.json，不改判定逻辑
    f = [x for x in f if rulereg.is_enabled(x['rule_id'])]
    # 排序：丙级 > 严重 > 一般 > 轻微
    rank = {'严重': 0, '一般': 1, '轻微': 2}
    f.sort(key=lambda x: (x.get('grade_clause') != '丙', rank.get(x['severity'], 3), -x.get('deduction', 0)))
    return f
