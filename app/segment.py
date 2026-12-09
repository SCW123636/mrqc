"""文书识别：按页标题与关键词将 OCR 分页归并为病历文书。"""
import re

# 顺序即优先级：先匹配更具体的文书
RULES = [
    ('会诊记录', ['会诊记录', '会诊单', '会诊邀请单', '院外会诊']),
    ('手术记录', ['手术记录', '术前小结', '术前讨论', '麻醉记录', '手术安全核查']),
    ('医嘱单', ['医嘱单', '医瞩单', '长期医嘱', '临时医嘱', '长期医瞩', '临时医瞩']),
    ('检验报告', ['检验报告', '血型鉴定', '检验仪器', '标本类型']),
    ('检查报告', ['CT诊断报告', '磁共振', '心电图', '超声', 'X线', '报告单', '影像号']),
    ('知情同意', ['知情同意书', '授权委托书', '告知书', '告知单', '入院须知', '用血费用', '自愿']),
    ('护理文书', ['护理评估', '护理记录', '风险评估', 'Barthel', '营养风险', '跌倒', '压疮',
                  '心电监护', '体温单', '血糖数据', '输注记录', '皮肤和组织评估', '自理能力',
                  '陪伴告知', '误吸风险', '呼吸支持', 'Morse', '护士长签']),
    ('病案首页', ['住院病案首页', '病案首页']),
    ('出院记录', ['出院小结', '出院记录']),
    ('入院记录', ['入院记录']),
    ('病程记录', ['病程记录']),
]

DOC_NAMES = {
    '病案首页': '住院病案首页', '出院记录': '出院记录（小结）', '入院记录': '入院记录',
    '病程记录': '病程记录', '会诊记录': '会诊记录', '知情同意': '知情同意及告知文书',
    '护理文书': '护理文书', '检验报告': '检验报告', '检查报告': '检查报告',
    '医嘱单': '医嘱单', '手术记录': '手术相关记录', '其他': '其他文书',
}


def classify_page(text):
    head = re.sub(r'\s', '', text[:260])
    for typ, kws in RULES:
        if any(k.replace(' ', '') in head for k in kws):
            return typ
    if '病案号' in head and ('出院时间' in head or '入院时间' in head):
        return '病案首页'
    if '病案号' in head and '姓名' in head and '出院' in head:
        return '病案首页'
    return '其他'


def page_types(pages):
    types = {}
    last = '其他'
    for no in sorted(pages):
        t = classify_page(pages[no])
        if t == '其他':
            head = re.sub(r'\s', '', pages[no][:80])
            # 无标题的续页：继承上一份文书
            if last in ('护理文书', '病案首页', '病程记录', '医嘱单', '检验报告', '检查报告') and head:
                t = last
        types[no] = t
        last = t
    return types


def _ranges(nums):
    if not nums:
        return ''
    nums = sorted(nums)
    out, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append(str(start) if start == prev else f'{start}-{prev}')
        start = prev = n
    out.append(str(start) if start == prev else f'{start}-{prev}')
    return ','.join(out)


def build(pages):
    types = page_types(pages)
    grouped = {}
    for no, t in types.items():
        grouped.setdefault(t, []).append(no)
    docs = []
    for t, nums in sorted(grouped.items(), key=lambda kv: min(kv[1])):
        docs.append({'type': t, 'name': DOC_NAMES.get(t, t), 'pages': sorted(nums),
                     'page_ranges': _ranges(nums), 'page_start': min(nums),
                     'page_end': max(nums), 'present': True})
    return {'types': types, 'docs': docs,
            'counts': {t: len(n) for t, n in grouped.items()}}


def has_type(seg, t):
    return any(d['type'] == t for d in seg['docs'])


def pages_of(seg, t):
    for d in seg['docs']:
        if d['type'] == t:
            return d['pages']
    return []


def text_of(pages, seg, t, limit=None):
    nums = pages_of(seg, t)
    txt = '\n'.join(pages[n] for n in nums)
    return txt[:limit] if limit else txt


def find_pages(pages, keyword):
    return [n for n in sorted(pages) if keyword in pages[n]]
