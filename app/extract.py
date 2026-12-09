"""结构化抽取：从 OCR 文本中提取患者信息、诊断、编码、时限节点、签名、用药线索。"""
import json, os, re, datetime
from . import config, segment

with open(os.path.join(config.BASE_DIR, 'icd_subset.json'), encoding='utf-8') as _f:
    ICD = json.load(_f)
with open(os.path.join(config.BASE_DIR, 'drug_subset.json'), encoding='utf-8') as _f:
    DRUG = json.load(_f)

DT_RE = re.compile(r'(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})\s*日?[\sT]*(\d{1,2})\s*[时:：]\s*(\d{1,2})\s*分?')


def parse_dt(text):
    m = DT_RE.search(text or '')
    if not m:
        return None
    try:
        return datetime.datetime(*[int(x) for x in m.groups()])
    except ValueError:
        return None


def _clean(s):
    s = re.sub(r'^[\s、，,。；;：:\-—]+', '', s or '')
    s = re.sub(r'[\s、，,。；;]+$', '', s)
    return s.strip()


def _name(pages):
    from collections import Counter
    cands = []
    for no in sorted(pages)[:12]:
        for m in re.finditer(r'姓名[:：]?\s*([\u4e00-\u9fa5]{2,3})(?=科室|性别|病区|床|住院|生|年|$|[\s，,])',
                             pages[no]):
            cands.append(m.group(1))
    if not cands:
        return ''
    return Counter(cands).most_common(1)[0][0]


def _sex(pages):
    from collections import Counter
    c = Counter()
    for t in pages.values():
        for m in re.finditer(r'性别[:：]?\s*([男女])(?=科室|病区|床|年|生|$|[\s，,])', t):
            c[m.group(1)] += 1
    return c.most_common(1)[0][0] if c else ''


def _first_group(pattern, text, flags=0):
    m = re.search(pattern, text or '', flags)
    return m.groups() if m else None


def _diagnosis_block(text, start_kw, stop_kws):
    i = text.find(start_kw)
    if i < 0:
        return ''
    chunk = text[i + len(start_kw):]
    cut = len(chunk)
    for kw in stop_kws:
        j = chunk.find(kw)
        if 0 <= j < cut:
            cut = j
    return chunk[:cut]


def _split_diagnoses(block):
    block = re.sub(r'\s+', '', block)
    parts = re.split(r'(?<![\d.])\d{1,2}、', block)
    out = []
    for p in parts:
        p = _clean(p)
        p = re.sub(r'^\d+[、.]?', '', p)
        if not p or len(p) < 2:
            continue
        if any(k in p for k in ('入院病情', '出院情况', '疾病编码', '主要诊断', '其他诊断')):
            continue
        p = re.split(r'[，,；;]', p)[0]
        if len(p) > 40:
            continue
        out.append(p)
    return out


def code_for(name):
    """在 ICD 子集中查找诊断对应编码（精确名 > 名称包含）。"""
    def norm(s):
        s = (s or '').replace('Ⅰ', 'I').replace('Ⅱ', 'II').replace('Ⅲ', 'III').replace('Ⅳ', 'IV')
        return re.sub(r'[\s（）()]', '', s)
    name = norm(name)
    best = None
    for code, info in ICD.items():
        n = norm(info.get('name', ''))
        if not n:
            continue
        if n == name:
            return code
        if (name in n or n in name) and len(n) >= 3:
            if best is None or abs(len(n) - len(name)) < abs(len(norm(ICD[best]['name'])) - len(name)):
                best = code
    return best


def _diagnoses(pages, seg):
    disch_text = segment.text_of(pages, seg, '出院记录')
    adm_text = segment.text_of(pages, seg, '入院记录')
    course_text = segment.text_of(pages, seg, '病程记录')

    result = []
    seen = set()
    disch_pages = segment.pages_of(seg, '出院记录')
    block = _diagnosis_block(disch_text, '出院诊断',
                             ['入院时主要', '主要化验', '入院诊断', '门诊诊断',
                              '出院医嘱', '医师签名', '出院日期', '出院情况', '随访'])
    for name in _split_diagnoses(block):
        if name not in seen:
            seen.add(name)
            result.append({'name': name, 'source': '出院记录', 'page': disch_pages[0] if disch_pages else None})
    primary = ''
    home_text = segment.text_of(pages, seg, '病案首页')
    m = re.search(r'主要诊断[:：]\s*([^\n，,；;]{2,20})', home_text)
    if m:
        primary = _clean(m.group(1))
    if not primary and result:
        primary = result[0]['name']
    # 入院诊断补充（仅用于一致性比对）
    adm_block = _diagnosis_block(adm_text, '初步诊断', ['48小时内', '医师签名', '拟诊讨论'])
    adm_diags = _split_diagnoses(adm_block)
    for d in result:
        d['code'] = code_for(d['name'])
        if not d['code']:
            idx = home_text.find(d['name'][:6])
            window = home_text[max(0, idx - 30):idx + 100] if idx >= 0 else ''
            m = re.search(r'[A-Z]\d{2}\.\d{2,3}[0-9A-Zx*.]*', window)
            if m:
                d['code'] = m.group(0)
        d['primary'] = (d['name'] == primary)
    return {'list': result, 'primary': primary, 'admission_list': adm_diags[:20],
            'discharge_raw': block[:1200]}


def _timeline(pages):
    out = {}
    for no in sorted(pages):
        t = pages[no]
        if '首次病程' in t and 'first_course' not in out:
            m = re.search(r'([\s\S]{0,40})首次病程', t)
            np = parse_dt(m.group(1)) if m else None
            if np:
                out['first_course'] = {'dt': np, 'page': no, 'raw': m.group(0)[-40:].strip()}
        m = re.search(r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2})\s*[^\n]{0,14}主治医师首次查房', t)
        if m and 'attending_first' not in out:
            out['attending_first'] = {'dt': parse_dt(m.group(1) + ' ' + m.group(2)), 'page': no,
                                      'raw': m.group(0)[:60]}
        m = re.search(r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2})\s*[^\n]{0,14}(?:主任|副主任)医师首次查房', t)
        if m and 'director_first' not in out:
            out['director_first'] = {'dt': parse_dt(m.group(1) + ' ' + m.group(2)), 'page': no,
                                     'raw': m.group(0)[:60]}
        m = re.search(r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2})\s*[^\n]{0,14}主治医师查房', t)
        if m and 'attending_any' not in out:
            out['attending_any'] = {'dt': parse_dt(m.group(1) + ' ' + m.group(2)), 'page': no,
                                    'raw': m.group(0)[:60]}
    return out


def _admission_mentions(pages):
    out = []
    for no in sorted(pages):
        t = pages[no]
        for m in re.finditer(r'入院(?:日期)?时间[:：]?', t):
            seg = t[m.end():m.end() + 40]
            dt = parse_dt(seg)
            if dt:
                out.append({'page': no, 'dt': dt, 'raw': re.sub(r'\s+', ' ', seg[:26]).strip()})
        for m in re.finditer(r'入院日期时间[:：]?', t):
            dt = parse_dt(t[m.end():m.end() + 40])
            if dt and not any(x['page'] == no and x['dt'] == dt for x in out):
                out.append({'page': no, 'dt': dt, 'raw': t[m.end():m.end() + 26].strip()})
    return out


def _discharge_mentions(pages):
    out = []
    for no in sorted(pages):
        t = pages[no]
        for m in re.finditer(r'出院时间[:：]?', t):
            dt = parse_dt(t[m.end():m.end() + 40])
            if dt:
                out.append({'page': no, 'dt': dt, 'raw': re.sub(r'\s+', ' ', t[m.end():m.end() + 26]).strip()})
    return out


def _signatures(pages, seg):
    adm_pages = segment.pages_of(seg, '入院记录')
    adm_text = '\n'.join(pages[p] for p in adm_pages)
    upper_missing = bool(re.search(r'上级医师签名[:：]?\s*(?:\n|$)|\n上级医师[:：]?\s*(?:\n|$)', adm_text))
    doctors = re.findall(r'医师签名[:：]?\s*([\u4e00-\u9fa5]{2,4})', adm_text)
    disch_pages = segment.pages_of(seg, '出院记录')
    disch_text = '\n'.join(pages[p] for p in disch_pages)
    disch_signed = bool(re.search(r'(?:医师|医生)签名[:：]?\s*[\u4e00-\u9fa5]{2,4}', disch_text))
    return {'upper_missing': upper_missing, 'admission_doctors': list(dict.fromkeys(doctors)),
            'admission_signed': bool(doctors), 'discharge_signed': disch_signed}


def _heart_function(pages):
    out = []
    for no in sorted(pages):
        for m in re.finditer(r'心功能[\s\S]{0,20}?级', pages[no]):
            raw = m.group(0)
            roman = re.sub(r'[^IVXⅠⅡⅢⅣivx\-—~至]', '', raw)
            roman = (roman.replace('Ⅰ', 'I').replace('Ⅱ', 'II').replace('Ⅲ', 'III').replace('Ⅳ', 'IV')
                     .replace('l', 'I').replace('|', 'I'))
            if 'III' in roman or 'II-III' in roman or 'II—III' in roman:
                norm = 'II-III级'
            elif 'II' in roman:
                norm = 'II级'
            elif 'III' in roman:
                norm = 'III级'
            else:
                continue
            out.append({'page': no, 'raw': raw.strip(), 'norm': norm})
    # 去重同页同结论
    seen, res = set(), []
    for x in out:
        k = (x['page'], x['norm'])
        if k not in seen:
            seen.add(k)
            res.append(x)
    return res


def _labs(pages):
    aliases = {
        '白蛋白': ['白蛋白'],
        'ALT': ['ALT', '丙氨酸氨基转移酶'],
        'AST': ['AST', '天门冬氨酸氨基转移酶'],
        '总胆红素': ['总胆红素'],
        '肌酐': ['肌酐'],
    }
    out = {}
    for no in sorted(pages):
        t = pages[no]
        for name, names in aliases.items():
            for alias in names:
                for m in re.finditer(alias + r'[^\d\n]{0,10}([\d.]+)\s*([a-zA-Zμ/]*)', t):
                    unit = m.group(2) or ''
                    if name == '白蛋白' and 'g/L' not in unit:
                        continue
                    out.setdefault(name, []).append({
                        'value': m.group(1), 'unit': unit, 'page': no,
                        'raw': re.sub(r'\s+', ' ', t[m.start():m.start() + 26])})
    return out


def _keyword_pages(pages, kws):
    res = {}
    for kw in kws:
        res[kw] = [no for no in sorted(pages) if kw in pages[no]]
    return res


def extract(pages, seg):
    home_text = segment.text_of(pages, seg, '病案首页')
    dob = _first_group(r'出生日期[:：]?\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', home_text)
    dob_s = f'{dob[0]}-{int(dob[1]):02d}-{int(dob[2]):02d}' if dob else ''
    ages = []
    for no in sorted(pages):
        for m in re.finditer(r'年龄[:：]?\s*(\d{1,3})\s*岁', pages[no]):
            ages.append({'value': int(m.group(1)), 'page': no})
        for m in re.finditer(r'年龄：\s*(\d{1,3})岁', pages[no]):
            ages.append({'value': int(m.group(1)), 'page': no})
    # 去重
    seen, age_list = set(), []
    for a in ages:
        k = (a['value'], a['page'])
        if k not in seen:
            seen.add(k)
            age_list.append(a)

    record_no = ''
    m = re.search(r'(?:病案号|住院号)[:：]?\s*(\d{6,})', home_text) or \
        re.search(r'(?:病案号|住院号)[:：]?\s*(\d{6,})', segment.text_of(pages, seg, '出院记录'))
    if m:
        record_no = m.group(1)

    dept = ''
    _dept_text = home_text + '\n' + segment.text_of(pages, seg, '出院记录') + '\n' + segment.text_of(pages, seg, '入院记录')
    m = re.search(r'科室[:：]?\s*([\u4e00-\u9fa5A-Za-z（）()]+?)(?=病区|床|住院号|$)', _dept_text)
    if m:
        dept = m.group(1)

    diag = _diagnoses(pages, seg)
    timeline = _timeline(pages)
    adm_times = _admission_mentions(pages)
    dis_times = _discharge_mentions(pages)
    main_adm = adm_times[0]['dt'] if adm_times else None
    main_dis = dis_times[0]['dt'] if dis_times else None
    if timeline.get('first_course') and main_adm:
        timeline['first_course']['hours'] = round(
            (timeline['first_course']['dt'] - main_adm).total_seconds() / 3600, 2)
    if timeline.get('attending_first') and main_adm:
        timeline['attending_first']['hours'] = round(
            (timeline['attending_first']['dt'] - main_adm).total_seconds() / 3600, 2)
    if timeline.get('director_first') and main_adm:
        timeline['director_first']['hours'] = round(
            (timeline['director_first']['dt'] - main_adm).total_seconds() / 3600, 2)

    # 首页年龄：优先取病案首页年龄栏，避免使用其他文书的年龄
    age_home = None
    for no in segment.pages_of(seg, '病案首页'):
        m = re.search(r'年龄[:：]?\s*(\d{1,3})\s*岁', pages[no])
        if m:
            age_home = int(m.group(1))
            break
    if age_home is None and age_list:
        age_home = age_list[0]['value']

    return {
        'patient': {
            'name': _name(pages), 'sex': _sex(pages), 'dob': dob_s,
            'age_homepage': age_home,
            'ages': age_list[:20], 'record_no': record_no, 'dept': dept,
        },
        'admission_time': {'dt': main_adm, 'mentions': adm_times},
        'discharge_time': {'dt': main_dis, 'mentions': dis_times},
        'diagnoses': diag,
        'timeline': timeline,
        'signatures': _signatures(pages, seg),
        'heart_function': _heart_function(pages),
        'labs': _labs(pages),
        'keywords': _keyword_pages(pages, ['美罗培南', 'CRAB', '碳青霉烯', '鲍曼不动杆菌', '氨曲南',
                                          '万古霉素', '输血', '病危', '病重', '抢救', '知情同意',
                                          '股静脉穿刺置管术', '38.9304']),
    }


def to_display(facts):
    """把 datetime 转成可 JSON 序列化的结构。"""
    def conv(o):
        if isinstance(o, datetime.datetime):
            return o.strftime('%Y-%m-%d %H:%M')
        if isinstance(o, dict):
            return {k: conv(v) for k, v in o.items()}
        if isinstance(o, list):
            return [conv(v) for v in o]
        return o
    return conv(facts)


def summary(facts):
    p = facts['patient']
    diag = facts['diagnoses']
    return {
        'name': p.get('name'), 'sex': p.get('sex'), 'age': p.get('age_homepage'),
        'dob': p.get('dob'), 'record_no': p.get('record_no'), 'dept': p.get('dept'),
        'admission': (facts.get('admission_time') or {}).get('dt'),
        'discharge': (facts.get('discharge_time') or {}).get('dt'),
        'primary_diagnosis': diag.get('primary'),
        'diagnosis_count': len(diag.get('list') or []),
        'diagnoses': [d['name'] for d in (diag.get('list') or [])][:20],
    }


def context_text(pages, seg, facts, max_chars=14000):
    """为内涵质控构造上下文：核心文书原文 + 文书目录。"""
    parts = []
    parts.append('【文书目录】\n' + '\n'.join(
        f"- {d['name']}：第 {d['page_ranges']} 页（共{len(d['pages'])}页）" for d in seg['docs']))
    parts.append('【病案首页】\n' + segment.text_of(pages, seg, '病案首页', 3500))
    parts.append('【出院记录】\n' + segment.text_of(pages, seg, '出院记录', 4500))
    parts.append('【入院记录】\n' + segment.text_of(pages, seg, '入院记录', 3500))
    cp = segment.pages_of(seg, '病程记录')
    if cp:
        parts.append('【首次病程记录】\n' + pages[cp[0]][:3000])
    parts.append('【结构化摘要】\n' + json.dumps(summary(facts), ensure_ascii=False, default=str))
    return '\n\n'.join(parts)[:max_chars]
