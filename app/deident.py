"""脱敏：在送模型前替换身份标识，保留临床信息。"""
import copy, re
from collections import Counter

ID_RE = re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)')
PHONE_RE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
ADDR_RE = re.compile(r'(?:现住址|户口地址|家庭住址|住址|地址)[:：]?\s*([^\n，,；;]{6,60})')
WORK_RE = re.compile(r'(?:工作单位及地址|工作单位|单位名称)[:：]?\s*([^\n，,；;]{4,50})')


def redact_pages(pages, facts):
    """返回 (脱敏后的分页文本, 还原映射, 统计)。同类不同值使用编号 token，避免还原串值。"""
    p = facts.get('patient') or {}
    mapping, counts, tokens, type_idx = {}, Counter(), {}, Counter()

    def token_for(type_name, value):
        key = (type_name, value)
        if key in tokens:
            return tokens[key]
        type_idx[type_name] += 1
        token = f'[{type_name}]' if type_idx[type_name] == 1 else f'[{type_name}{type_idx[type_name]}]'
        tokens[key] = token
        mapping[token] = value
        return token

    def replace(text, type_name, value):
        if not value or value not in text:
            return text
        token = token_for(type_name, value)
        counts[type_name] += text.count(value)
        return text.replace(value, token)

    out = {}
    for no, text in pages.items():
        t = text
        if p.get('name'):
            t = replace(t, '患者姓名', p['name'])
        if p.get('record_no'):
            t = replace(t, '住院号', p['record_no'])
        for doc in (facts.get('signatures') or {}).get('admission_doctors', [])[:4]:
            if len(doc) >= 2:
                t = replace(t, '医师姓名', doc)
        ids = ID_RE.findall(t)
        for v in dict.fromkeys(ids):
            t = replace(t, '身份证号', v)
        phones = PHONE_RE.findall(t)
        for v in dict.fromkeys(phones):
            t = replace(t, '联系电话', v)
        addrs = []
        for m in ADDR_RE.finditer(t):
            v = re.sub(r'\s+', '', m.group(1)).strip('：:')
            if len(v) >= 6 and v not in addrs:
                addrs.append(v)
        for v in addrs:
            t = replace(t, '地址', v)
        works = []
        for m in WORK_RE.finditer(t):
            v = re.sub(r'\s+', '', m.group(1)).strip('：:')
            if len(v) >= 4 and v not in works:
                works.append(v)
        for v in works:
            t = replace(t, '工作单位', v)
        out[no] = t

    stats = [{'type': k, 'count': v} for k, v in counts.items()]
    return out, mapping, {'total': sum(counts.values()), 'items': stats}


def redact_facts(facts):
    f = copy.deepcopy(facts)
    p = f.get('patient') or {}
    if p.get('name'):
        p['name'] = '[患者姓名]'
    if p.get('record_no'):
        p['record_no'] = '[住院号]'
    sig = f.get('signatures') or {}
    if sig.get('admission_doctors'):
        sig['admission_doctors'] = ['[医师姓名]'] * len(sig['admission_doctors'])
    return f


def restore(text, mapping):
    if not text or not mapping:
        return text
    for token in sorted(mapping, key=len, reverse=True):
        text = text.replace(token, mapping[token])
    return text
