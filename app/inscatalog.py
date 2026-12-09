"""医保药品目录知识库：2025年国家医保药品目录结构化数据，构建、加载与文本匹配。

数据来源（官方公开）：
- 《国家基本医疗保险、生育保险和工伤保险药品目录（2025年）》
  https://www.nhsa.gov.cn/art/2025/12/7/art_53_18971.html
- 《医疗保障基金智能审核和监控规则库框架体系（1.0版）》
  http://www.nhsa.gov.cn/module/download/downfile.jsp?classid=0&filename=945995fbfe4f4618b777a2a8cd288453.pdf
- 上海执行口径：沪医保医管发〔2025〕40号
  https://ybj.sh.gov.cn/qtwj/20260104/3d5b634c0163425aad9dabd9d3efae52.html

口径说明：目录共 3,253 个品种（西药 1,446、中成药 1,335、谈判 472），
本文件按剂型拆分为 3,769 条条目便于医嘱匹配；饮片 892 条。来源登记见
external/知识库来源与版本.md。

运行期只读 data/rules/yb_catalog_2025.json；目录升级时执行：
    python -m app.inscatalog <药品目录PDF路径>
重新生成，并保留 _meta 中的来源与校验信息。
"""
import hashlib
import json
import os
import re

from . import config

CATALOG_PATH = os.path.join(config.RULES_DIR, 'yb_catalog_2025.json')
SOURCE_URL = 'https://www.nhsa.gov.cn/art/2025/12/7/art_53_18971.html'
SOURCE_NAME = '国家基本医疗保险、生育保险和工伤保险药品目录（2025年）'
RULE_FRAMEWORK = '医疗保障基金智能审核和监控规则库框架体系（1.0版）'

_CACHE = None
_ALIAS_INDEX = None

# 医嘱文本中的用药线索：给药途径、剂型、剂量单位、医保类别标记
_CTX_OK = re.compile(
    r'注射|静滴|静推|静注|静脉|口服|外涂|外用|皮下|肌注|含服|雾化|滴眼|滴鼻|塞肛|'
    r'qd|bid|tid|qid|qn|qm|q\d|st|prn|'
    r'片|胶囊|颗粒|口服液|软膏|乳膏|凝胶|栓|散|丸|合剂|糖浆|混悬|喷雾|贴剂|气雾|滴眼液|'
    r'支|盒|瓶|袋|mg|ml|g\b|单位|iu|'
    r'[\[【(（]\s*(?:基|毕|袋|总|从)?\s*[\]】)）]?\s*[<《(（]?\s*[甲乙中自]',
    re.I)
# 检验/检查项目干扰词：出现时且无明确给药线索，不作为药品
_CTX_BAD = re.compile(
    r'测定|检测|试剂|还原酶|脱氢酶|转移酶|抗体|抗原|培养|涂片|镜检|影像|超声|CT|MR|'
    r'心电图|血细胞|生化|球蛋白|蛋白测定|浓度|含量|计数|比积|分类')
_FORM_HINTS = [
    ('注射', ('注射', '静滴', '静推', '静注', '静脉', '皮下', '肌注', '输液', '针剂')),
    ('口服', ('口服', '含服', '片', '胶囊', '颗粒', '散', '丸', '糖浆', '合剂', '口服液')),
    ('外用', ('外涂', '外用', '软膏', '乳膏', '凝胶', '贴', '洗剂', '酊剂')),
    ('吸入', ('吸入', '雾化', '气雾', '喷雾')),
    ('眼用', ('滴眼', '眼用', '眼膏')),
]


def _clean(v):
    return re.sub(r'\s+', '', v or '')


def _meta_default():
    return {'version': '2025年', 'effective': '2026-01-01', 'source': SOURCE_URL,
            'source_name': SOURCE_NAME, 'rule_framework': RULE_FRAMEWORK,
            'count': 0, 'limited': 0, 'parts': {}, 'built_at': ''}


def available():
    return os.path.exists(CATALOG_PATH)


def load():
    """加载目录；文件不存在时返回空目录，不影响其他质控规则。"""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    if not available():
        _CACHE = {'_meta': _meta_default(), 'drugs': [], 'herbs': []}
        return _CACHE
    with open(CATALOG_PATH, encoding='utf-8') as f:
        _CACHE = json.load(f)
    return _CACHE


def meta():
    m = dict(load().get('_meta') or _meta_default())
    m['available'] = available()
    return m


def _norm(s):
    s = (s or '').replace('（', '(').replace('）', ')').replace('【', '').replace('】', '')
    s = re.sub(r'[★*※◇☐□]', '', s)
    s = re.sub(r'[A-Za-z0-9%/\.\-（）()\[\]\s、，,：:；;]', '', s)
    return s


def core(name):
    """药品核心名：去掉括号内剂型/别名，用于同一药品去重。"""
    s = re.sub(r'[（(].*?[）)]', '', name or '')
    s = re.sub(r'^(注射用|注射用\s*)', '', s)
    return _norm(s)


def aliases(name):
    """目录名与括号内别名，供文本匹配。"""
    out = {name}
    for m in re.finditer(r'[（(]([^（）()]{2,30})[）)]', name or ''):
        out.add(m.group(1))
    base = re.sub(r'[（(].*?[）)]', '', name or '')
    if base:
        out.add(base)
    return {a for a in (_norm(x) for x in out) if len(a) >= 3}


def _alias_index():
    global _ALIAS_INDEX
    if _ALIAS_INDEX is not None:
        return _ALIAS_INDEX
    idx = {}
    for e in load().get('drugs', []):
        for a in aliases(e.get('n', '')):
            idx.setdefault(a, []).append(e)
    _ALIAS_INDEX = sorted(idx.items(), key=lambda kv: len(kv[0]), reverse=True)
    return _ALIAS_INDEX


def find_in_text(text):
    """返回文本中出现的目录药品：[(entry, alias, start, end)]，重叠位置取最长别名。"""
    if not text:
        return []
    hits, occupied = [], []
    for alias, entries in _alias_index():
        for m in re.finditer(re.escape(alias), text):
            start, end = m.start(), m.end()
            if any(start < e and end > s for s, e in occupied):
                continue
            occupied.append((start, end))
            for e in entries:
                hits.append((e, alias, start, end))
    return hits


def context_ok(text, start, end):
    """确认命中位置处于用药语境，避免把检验项目名当成药品。"""
    ctx = text[max(0, start - 30):min(len(text), end + 30)]
    if not _CTX_OK.search(ctx):
        return False
    if _CTX_BAD.search(ctx) and not re.search(r'注射|静滴|静推|口服|外涂|皮下|肌注|qd|bid|tid|st', ctx, re.I):
        return False
    return True


def _form_match(entry, hint):
    form = (entry.get('f') or '') + (entry.get('n') or '')
    mode, words = hint
    return any(w in form for w in words)


def pick_entry(entries, contexts):
    """同一药品多个剂型时，按医嘱语境选择最可能的剂型条目。"""
    if not entries:
        return None
    hints = []
    joined = ' '.join(contexts)
    for mode, words in _FORM_HINTS:
        if any(w in joined for w in words):
            hints.append((mode, words))
    for hint in hints:
        for e in entries:
            if _form_match(e, hint):
                return e
    with_note = [e for e in entries if e.get('note')]
    return (with_note or entries)[0]


def build_from_pdf(pdf_path, out_path=CATALOG_PATH):
    """解析官方PDF并生成结构化目录（离线执行，运行期不依赖pdfplumber）。"""
    import pdfplumber

    def rows_of(pdf):
        n = len(pdf.pages)
        heads = {}
        for i in range(6, n):
            t = (pdf.pages[i].extract_text() or '').lstrip()
            for h in ('西药部分', '中成药部分', '协议期内谈判药品', '中药饮片部分'):
                if t.startswith(h) and h not in heads:
                    heads[h] = i
        return heads

    def is_price(v):
        return bool(re.fullmatch(r'\*|[\d.]+\s*元.*', v or ''))

    def is_period(v):
        return bool(re.search(r'\d{4}年\d{1,2}月\d{1,2}日', v or ''))

    sha = hashlib.sha256(open(pdf_path, 'rb').read()).hexdigest()
    pdf = pdfplumber.open(pdf_path)
    heads = rows_of(pdf)
    parts = [('西药', heads.get('西药部分', 8), heads.get('中成药部分', 82)),
             ('中成药', heads.get('中成药部分', 82), heads.get('协议期内谈判药品', 125)),
             ('谈判', heads.get('协议期内谈判药品', 125), heads.get('中药饮片部分', 191)),
             ('饮片', heads.get('中药饮片部分', 191), len(pdf.pages))]
    drugs, herbs, seen = [], [], set()
    group = {}
    for part, a, b in parts:
        group = {}
        for i in range(a, b):
            try:
                tables = pdf.pages[i].extract_tables() or []
            except Exception:
                continue
            for tb in tables:
                for row in tb:
                    cells = [_clean(c) for c in row]
                    if not any(cells):
                        continue
                    if part == '饮片':
                        for k in (0, 3):
                            if len(cells) > k + 2 and re.fullmatch(r'\d+', cells[k] or '') \
                                    and cells[k + 1] and cells[k + 1] != '饮片名称':
                                key = (cells[k], cells[k + 1])
                                if key not in seen:
                                    seen.add(key)
                                    herbs.append({'no': cells[k], 'n': cells[k + 1],
                                                  'flag': cells[k + 2] or ''})
                        continue
                    code = cells[0] if cells else ''
                    if re.fullmatch(r'[XZ][A-Z0-9]{1,8}', code or ''):
                        label = next((c for c in cells[1:] if c), '')
                        if label:
                            group = {'code': code, 'name': label}
                        continue
                    cls_idx = next((j for j in range(len(cells) - 3) if cells[j] in ('甲', '乙')), None)
                    if cls_idx is None:
                        continue
                    no, name = cells[cls_idx + 1], cells[cls_idx + 2]
                    if not name or not re.fullmatch(r'★?\(?\d+\)?', no):
                        continue
                    rest = cells[cls_idx + 3:]
                    form, note = '', ''
                    if part == '西药':
                        form = rest[0] if rest else ''
                        note = rest[1] if len(rest) > 1 else ''
                    else:
                        note = ' '.join(x for x in rest if x and not is_price(x) and not is_period(x))
                    key = (part, no, name)
                    if key in seen:
                        continue
                    seen.add(key)
                    drugs.append({'no': no, 'n': name, 'f': form, 'c': cells[cls_idx],
                                  'p': part, 'note': note,
                                  'atc': group.get('code', ''), 'atcn': group.get('name', '')})
    pdf.close()
    meta_d = _meta_default()
    meta_d.update({
        'count': len(drugs), 'limited': sum(1 for d in drugs if '限' in (d.get('note') or '')),
        'parts': {'西药': sum(1 for d in drugs if d['p'] == '西药'),
                  '中成药': sum(1 for d in drugs if d['p'] == '中成药'),
                  '谈判': sum(1 for d in drugs if d['p'] == '谈判'),
                  '饮片': len(herbs)},
        'pdf_sha256': sha, 'built_at': __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M'),
    })
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump({'_meta': meta_d, 'drugs': drugs, 'herbs': herbs}, f,
                  ensure_ascii=False, separators=(',', ':'))
    return meta_d


if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2:
        print('用法: python -m app.inscatalog <医保药品目录PDF>')
        raise SystemExit(1)
    print(json.dumps(build_from_pdf(sys.argv[1]), ensure_ascii=False, indent=2))
