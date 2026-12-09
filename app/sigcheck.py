"""签名区域图像核验：OCR 定位签名栏 -> 裁剪 ROI -> 墨迹检测 -> 人工复核。

医院场景下的处理原则：
1. 只对含“签名/签字/签章”字样的页面按需渲染原图，避免全量图像处理；
2. OCR 仅用于定位打印体签名栏，不尝试识别手写签名内容（手写体 OCR 不可靠）；
3. 取签名栏右侧/上方的空白 ROI，做墨迹密度 + 连通域分析，剔除表格线与签名下划线；
4. 输出“检出笔迹 / 未检出 / 不确定”，只作为人工复核证据，不自动扣分、不自动改判。
"""
import os, re, time
import numpy as np

from . import config, ocr as ocr_engine

MAX_PAGES = 16          # 单病例最多核验的签名页数
DPI = 200               # 签名区域识别渲染分辨率
TIME_BUDGET = 180.0     # 秒，超时后停止后续页面，已核验结果照常返回
KEYWORDS = ('签名', '签字', '签章')
# 标签框内若混入这些表头元数据字段，说明是密集打印的表头行（如出院小结“患者签名：演示患者 性别：女”），
# 而非留空的签名栏；这类区域未检出墨迹时不发卡，避免误导
HEADER_FIELDS = ('性别', '年龄', '住院号', '床号', '病区', '科室', '入院日期', '出院日期',
                 '诊断', '姓名', '住院天数', '费用合计', '医保类型')
# OCR 常见混淆字，仅用于展示层规范化，避免报告出现“病思者/告知护上”等乱码
LABEL_FIX = (('签宇', '签字'), ('护上', '护士'), ('病思者', '患者'), ('病忠者', '患者'),
             ('病悲者', '患者'), ('病息者', '患者'), ('思者', '患者'), ('忠者', '患者'),
             ('悲者', '患者'), ('息者', '患者'), ('医瞩', '医嘱'))
# 签名栏标签词表：用于从“标签与签名被 OCR 合并成一个框”里剥离标签，判断是否内联填写
LABEL_WORDS = re.compile(
    r'(上级医师|记录医师|主治医师|主任医师|住院医师|会诊医师|医师|护士长|护士|'
    r'患者或患者委托人|患者或代理人|患者或家属|患者委托人|代理人|委托人|患者|病员|病重者|病危者|'
    r'家属|陪伴者|评估者|告知人|告知护士|告知|申请人|术者|助手|麻醉|审核|核对|填表|报告|'
    r'签名|签字|签章|上级|记录|日期|时间|本人|科室|病房|护理)')
SIG_RE = re.compile(r'(签名|签字|签章)[：:]?')

INK_RATIO_INK = 0.008     # 墨迹占比达到该值且笔画数足够 -> 检出笔迹
INK_RATIO_BLANK = 0.0035  # 低于该值 -> 未检出笔迹

RULE_DOC = {
    'R-SIGN-01': '入院记录', 'R-SIGN-02': '入院记录', 'R-SIGN-03': '出院记录',
    'R-CONSENT-01': '知情同意', 'R-CONSULT-01': '会诊记录',
}

STATUS_TEXT = {'ink': '检出笔迹', 'blank': '未检出笔迹', 'uncertain': '不确定'}
_RANK = {'ink': 0, 'uncertain': 1, 'blank': 2}


def _source_path(case):
    src = (case.get('meta') or {}).get('source_path') or ''
    if not src or not os.path.exists(src):
        return None
    ext = os.path.splitext(src)[1].lower()
    if ext not in ('.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff'):
        return None
    return src


class _DocPageSource:
    """按统一页码跨文书渲染原图：每份文书按自身页范围映射到本地页。"""

    def __init__(self, case, docs=None):
        from . import ingest
        self._resolve = ingest.resolve_page_source
        self.case = case
        self.docs = docs or []
        self._pdfs = {}

    def image(self, page_no):
        info = self._resolve(self.case, self.docs, page_no)
        if not info:
            return None
        if info['kind'] == 'pdf':
            import pymupdf
            path = info['path']
            doc = self._pdfs.get(path)
            if doc is None:
                doc = self._pdfs[path] = pymupdf.open(path)
            local = info['local']
            if not 1 <= local <= len(doc):
                return None
            pix = doc[local - 1].get_pixmap(dpi=DPI)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            return arr[:, :, :3].copy()
        from PIL import Image
        return np.array(Image.open(info['path']).convert('RGB'))

    def close(self):
        for doc in self._pdfs.values():
            try:
                doc.close()
            except Exception:
                pass
        self._pdfs.clear()


def _ocr_boxes(rgb):
    """返回 [{x1,y1,x2,y2,text}]，坐标基于整页像素。"""
    res = ocr_engine.recognize(np.ascontiguousarray(rgb[:, :, ::-1]))
    boxes = []
    for item in res or []:
        try:
            pts, text = item[0], item[1]
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            boxes.append({'x1': min(xs), 'y1': min(ys), 'x2': max(xs), 'y2': max(ys),
                          'text': str(text or ''), 'score': float(item[2]) if len(item) > 2 else 1.0})
        except Exception:
            continue
    return boxes


def _printed_field(b, min_score=0.55):
    """判断 OCR 框是否为打印体字段（用于限定 ROI 右边界，避免框住日期等打印内容）。"""
    t = re.sub(r'\s', '', b.get('text') or '')
    return len(t) >= 2 and b.get('score', 1.0) >= min_score


def _is_header_field(text):
    """标签框内是否混入了患者身份/表头元数据字段（密集打印的表头行，非真正签名栏）。"""
    t = re.sub(r'\s', '', text or '')
    return any(m in t for m in HEADER_FIELDS)


def _clean_label(text):
    """规范化签名栏标签里的常见 OCR 混淆字，仅影响展示。"""
    t = re.sub(r'\s', '', text or '')
    for a, b in LABEL_FIX:
        t = t.replace(a, b)
    return t


def _inline_value(text):
    """从“标签与签名被 OCR 合并的框”中提取内联填写内容，如“医师签名:刘琴”->“刘琴”。

    合并框常见于手写签名紧贴标签：OCR 会把签名并入标签文本框，导致标签右侧空白被误判为未签名。
    """
    t = re.sub(r'\s', '', text or '')
    ms = list(SIG_RE.finditer(t))
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(t)
        seg = t[m.end():end]
        seg = re.sub(r'[（）()、，,。.：:；;—\-_“”"\']+', '', seg)
        if not seg:
            continue
        # 剥离标签词（如“程曦上级医师签名”中的“上级医师”），剩余即内联填写内容
        seg = LABEL_WORDS.sub('', seg)
        seg = re.sub(r'[（）()、，,。.：:；;—\-_]+', '', seg)
        if seg:
            return seg[:12]
    return ''


def _regions(boxes, width, height):
    """定位签名栏：主区域取标签右侧空白，扩展区域覆盖整行及上下方，适配随手签名。"""
    labels = []
    for b in boxes:
        t = re.sub(r'\s', '', b['text'])
        if not t or '日期' in t:
            continue
        if any(k in t for k in KEYWORDS):
            # 过长（>20 字）通常是正文句子或抬头里碰巧含“签字/签名”，不是签名栏标签；
            # 其右侧 ROI 是正文，不能当签名位核验，直接跳过
            if len(t) > 20:
                continue
            # 只剩“签名/签字/签章”的框通常是护理表格的列头，右侧是相邻表格单元格，不是签名栏
            if re.sub(r'[（()）、，,。.：:；;]', '', t) in KEYWORDS:
                continue
            bw, bh2 = b['x2'] - b['x1'], b['y2'] - b['y1']
            # 竖排文字（护理记录表格列头）右侧是相邻表格内容，墨迹统计会误判，跳过
            if bh2 > 1.6 * max(bw, 1) and bh2 > 60:
                continue
            labels.append(b)

    regions = []
    for b in labels:
        bh = b['y2'] - b['y1']
        if bh < 8:
            continue
        right = width - 16
        for o in boxes:
            if o is b or not _printed_field(o):
                continue
            oh = o['y2'] - o['y1']
            overlap = min(b['y2'], o['y2']) - max(b['y1'], o['y1'])
            if overlap < 0.5 * min(bh, max(oh, 1)):
                continue
            if b['x2'] + 8 < o['x1'] < right:
                right = o['x1'] - 4
        x1 = b['x2'] + 8  # 留出标签笔画的安全间距，避免标签末笔渗入 ROI 被当成墨迹
        if right - x1 < 120:
            right = min(width - 8, x1 + 240)
        right = min(right, x1 + 520)
        band_top = b['y1'] - 1.2 * bh
        band_bottom = b['y2'] + 0.6 * bh
        # 上下边界避开相邻打印行，防止把上一行/下一行文字算作签名墨迹
        for o in boxes:
            if o is b or not _printed_field(o):
                continue
            if o['x2'] <= x1 or o['x1'] >= right:
                continue
            if o['y2'] <= b['y1'] - 2:
                band_top = max(band_top, o['y2'] + 3)
            elif o['y1'] >= b['y2'] + 2:
                band_bottom = min(band_bottom, o['y1'] - 3)
        band_top = max(0, int(band_top))
        band_bottom = min(height - 1, int(band_bottom))
        if band_bottom - band_top < 10:
            band_top = max(0, int(b['y1'] - 0.8 * bh))
            band_bottom = min(height - 1, int(b['y2'] + 0.5 * bh))

        # 扩展区域：手写签名常压在线上、写到标签左侧或行上方，扩大搜索后靠 OCR 掩膜剔除打印内容
        wide = {'x1': max(0, int(b['x1'] - 420)),
                'y1': max(0, int(b['y1'] - 2.8 * bh)),
                'x2': min(width - 8, int(b['x2'] + 700)),
                'y2': min(height - 1, int(b['y2'] + 1.4 * bh))}
        regions.append({
            'label': b['text'], 'too_narrow': right - x1 < 36,
            'is_header': _is_header_field(b['text']),  # 表头元数据行，非真正签名栏
            'inline': _inline_value(b['text']),        # 标签框内已内联填写的签名内容
            'label_box': {'x1': max(0, int(b['x1'] - 6)), 'y1': max(0, int(b['y1'] - 0.5 * bh)),
                          'x2': min(width - 1, int(b['x2'] + 30)), 'y2': min(height - 1, int(b['y2'] + 0.5 * bh))},
            'primary': {'x1': int(x1), 'y1': band_top,
                        'x2': int(min(width - 8, max(right, x1 + 36))), 'y2': band_bottom},
            'wide': wide,
        })

    # 同一行重复标签去重
    out = []
    for r in regions:
        pr = r['primary']
        dup = False
        for q in out:
            qr = q['primary']
            ix = min(pr['x2'], qr['x2']) - max(pr['x1'], qr['x1'])
            iy = min(pr['y2'], qr['y2']) - max(pr['y1'], qr['y1'])
            if ix > 0.4 * (pr['x2'] - pr['x1']) and iy > 0.6 * (pr['y2'] - pr['y1']):
                dup = True
                break
        if not dup:
            out.append(r)
    return out[:4]


def _otsu(gray):
    import cv2
    return float(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0])


def _mask_rects(boxes, roi, min_score=0.55):
    """扩展区域内需要剔除的打印体字段（标签、日期、相邻正文）。"""
    rects = []
    for o in boxes:
        if not _printed_field(o, min_score):
            continue
        if min(roi['x2'], o['x2']) - max(roi['x1'], o['x1']) <= 2:
            continue
        if min(roi['y2'], o['y2']) - max(roi['y1'], o['y1']) <= 2:
            continue
        rects.append((o['x1'] - roi['x1'], o['y1'] - roi['y1'],
                      o['x2'] - roi['x1'], o['y2'] - roi['y1']))
    return rects


def _ink_stats(gray, masks=None):
    """灰度 ROI 的墨迹统计：剔除打印体、表格线、下划线与噪点后的有效笔迹。"""
    import cv2
    h, w = gray.shape
    if h < 12 or w < 12:
        return {'ratio': 0.0, 'components': 0}
    thr = int(np.clip(_otsu(gray), 110, 180))
    bw = (gray < thr).astype(np.uint8) * 255
    for mx1, my1, mx2, my2 in masks or []:
        cv2.rectangle(bw, (int(mx1) - 2, int(my1) - 2), (int(mx2) + 2, int(my2) + 2), 0, -1)

    # 长横线（签名下划线、表格线）与长竖线（表格边框）
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(18, min(w // 3, 220)), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(18, h // 2)))
    lines = cv2.bitwise_or(cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk),
                           cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk))
    lines = cv2.dilate(lines, np.ones((3, 3), np.uint8), iterations=1)
    clean = cv2.bitwise_and(bw, cv2.bitwise_not(lines))
    clean = cv2.morphologyEx(clean, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))

    n, _, stats, _ = cv2.connectedComponentsWithStats(clean, 8)
    comps, area = 0, 0
    for i in range(1, n):
        x, y, cw, ch, a = stats[i]
        if a < 10:
            continue
        if cw > 0.9 * w and ch < 0.25 * h:
            continue
        if ch > 0.9 * h and cw < 0.25 * w:
            continue
        if a > 0.5 * w * h:
            continue
        comps += 1
        area += a
    # 扩展区域较宽时按典型签名宽度归一，避免墨迹占比被稀释
    denom = float(h * min(w, 440))
    return {'ratio': area / max(1.0, denom), 'components': comps}


def _classify(stat, too_narrow):
    if too_narrow:
        return 'uncertain'
    if stat['components'] == 0 or stat['ratio'] < INK_RATIO_BLANK:
        return 'blank'
    if stat['ratio'] >= INK_RATIO_INK and stat['components'] >= 2:
        return 'ink'
    return 'uncertain'


def _verdict(status, stat):
    if status == 'ink':
        return f"检出笔迹：墨迹占比 {stat['ratio'] * 100:.1f}%，有效笔画 {stat['components']} 段"
    if status == 'blank':
        return '未检出笔迹：签名栏区域接近空白，可能未签名或笔迹过淡；打印/电子签名请以文本与原件为准'
    return f"不确定：墨迹占比 {stat['ratio'] * 100:.1f}%，需人工核对原件"


def run(case_id, case_dir, case, pages, seg=None, docs=None):
    """执行签名图像核验，返回结果字典（不修改任何评分/结论）。"""
    docs = docs or []
    src = _source_path(case)
    renderable = ('.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff')
    has_doc_source = any(
        os.path.exists(d.get('file_path') or '')
        and os.path.splitext(d.get('file_path') or '')[1].lower() in renderable
        for d in docs)
    if not src and not has_doc_source:
        return {'available': False, 'checks': [], 'summary': {},
                'reason': '该病例没有原始 PDF/图片（仅有 OCR 文本），无法做签名图像核验，请人工核对原件。'}

    kw_pages = [no for no in sorted(pages) if any(k in (pages[no] or '') for k in KEYWORDS)]
    # 关键词可能漏检：把签名类规则涉及的文书页（入院/出院/知情同意/会诊）也纳入，
    # 以更高 DPI 复扫，补回 150 DPI 入库 OCR 没识别到的签名栏
    doc_pages = set()
    for d in (seg or {}).get('docs', []) or []:
        if d.get('type') in RULE_DOC.values():
            doc_pages.update(d.get('pages') or [])
    sig_pages = sorted(set(kw_pages) | doc_pages)
    if not sig_pages:
        return {'available': False, 'checks': [], 'summary': {},
                'reason': '全篇未检索到签名栏文本，无需图像核验。'}

    # 优先核验上级医师签名、患方签名等关键页；有关键词命中的页优先于纯文书补扫页
    def _weight(no):
        t = pages.get(no) or ''
        has_kw = any(k in t for k in KEYWORDS)
        if '上级医师签名' in t or '患者或患者委托人签名' in t:
            key = 3
        elif has_kw:
            key = 2
        else:
            key = 1
        return (key, -no)
    picked = sorted(sorted(sig_pages, key=_weight, reverse=True)[:MAX_PAGES])

    started = t0 = time.time()
    checks, skipped = [], []
    try:
        ocr_engine.get_engine()
        ps = _DocPageSource(case, docs)
    except Exception as e:
        return {'available': False, 'checks': [], 'summary': {},
                'reason': f'签名图像核验初始化失败：{type(e).__name__}: {e}'}

    out_dir = os.path.join(case_dir, 'signatures')
    os.makedirs(out_dir, exist_ok=True)
    try:
        for no in picked:
            if time.time() - t0 > TIME_BUDGET:
                skipped = [p for p in picked if p > no]
                break
            try:
                rgb = ps.image(no)
            except Exception:
                rgb = None
            if rgb is None:
                skipped.append(no)
                continue
            boxes = _ocr_boxes(rgb)
            regions = _regions(boxes, rgb.shape[1], rgb.shape[0])
            if not regions:
                skipped.append(no)
                continue
            for i, reg in enumerate(regions, 1):
                best = None
                for kind, roi in (('primary', reg['primary']), ('wide', reg['wide'])):
                    crop = rgb[roi['y1']:roi['y2'], roi['x1']:roi['x2']]
                    if crop.size == 0:
                        continue
                    gray = np.asarray(crop).mean(axis=2).astype(np.uint8)
                    # 主区域是留空的签名位，不掩膜 OCR 文字（否则被识别的手写签名会被当打印字删掉，造成假阴性）；
                    # 扩展区域会扫到相邻打印行，只掩膜高置信打印体（>=0.80）
                    masks = [] if kind == 'primary' else _mask_rects(boxes, roi, 0.80)
                    stat = _ink_stats(gray, masks)
                    status = _classify(stat, reg.get('too_narrow') if kind == 'primary' else False)
                    cand = {'status': status, 'stat': stat, 'roi': roi, 'kind': kind}
                    if best is None or _RANK[status] < _RANK[best['status']]:
                        best = cand
                    if status == 'ink':
                        break
                if not best:
                    continue
                # 表头元数据行（如出院小结表头“患者签名：演示患者 性别：女”）不是真正的签名栏：
                # 没有真实墨迹时一律不发卡；即使内联识别到文字也视为打印元数据，不作签名证据
                if reg.get('is_header'):
                    if best['status'] != 'ink':
                        continue
                    reg['inline'] = ''
                inline = reg.get('inline') or ''
                # 标签框内已内联填写签名（OCR 把签名并入标签框）时，右侧留空会被误判为未签名；
                # 以 OCR 识别到的文字作为“已填写”证据。ROI 只有弱墨迹（多为表格线/相邻打印字）时
                # 同样改用标签框截图，避免展示误导性的区域图
                weak_ink = (best['status'] == 'ink' and best['stat']['ratio'] < 0.02
                            and best['stat']['components'] < 5)
                if inline and (best['status'] != 'ink' or weak_ink):
                    roi, status, stat = reg['label_box'], 'ink', best['stat']
                    method = 'ocr_text'
                    verdict = (f'签名栏内已识别文字“{inline}”，判定为已填写'
                               f'（OCR 识别，建议核对原件是否手写/电子签名）')
                else:
                    roi, status, stat = best['roi'], best['status'], best['stat']
                    method = 'roi'
                    verdict = _verdict(status, stat)
                    if best['kind'] == 'wide' and status == 'ink':
                        verdict = '扩展区域' + verdict
                crop = rgb[roi['y1']:roi['y2'], roi['x1']:roi['x2']]
                name = f'p{no:03d}_{i}.png'
                try:
                    from PIL import Image
                    Image.fromarray(crop).save(os.path.join(out_dir, name))
                except Exception:
                    name = ''
                checks.append({
                    'page': no, 'label': _clean_label(reg['label'])[:24],
                    'status': status, 'status_text': STATUS_TEXT[status],
                    'method': method, 'inline': inline,
                    'ink_ratio': round(stat['ratio'], 4), 'components': stat['components'],
                    'verdict': verdict,
                    'region': '扩展' if best['kind'] == 'wide' else '主区域',
                    'image': name,
                    'image_url': f'/api/cases/{case_id}/signature/{name}' if name else '',
                })
    finally:
        ps.close()

    summary = {'ink': 0, 'blank': 0, 'uncertain': 0}
    for c in checks:
        summary[c['status']] += 1
    note = ''
    if skipped:
        note = f"第 {'、'.join(str(x) for x in skipped)} 页未检出可用签名栏或超出核验时间预算。"
    return {'available': True, 'source': os.path.basename(src) if src else '', 'dpi': DPI,
            'pages_checked': len(picked) - len(skipped), 'skipped_pages': skipped,
            'checks': checks, 'summary': summary, 'note': note,
            'elapsed': round(time.time() - started, 1),
            'disclaimer': '图像核验仅辅助人工复核，不自动改变签名项结论，最终以原件为准。'}


def attach(findings, sig, seg=None):
    """把图像核验结果追加到签名类缺陷的对照信息中（仅展示证据，不改判定）。

    匹配按“归属层”进行，避免把别的页/别的文书的签名图错挂到当前缺陷：
      1. 签名图所在页 == 缺陷页 → 直接挂载（最强锚点）；
      2. 否则要求签名图与缺陷归属于同一份文书（按 seg 文档页码集合判定）；
      3. 都不满足则不挂载 —— 挂一张无关页的图比无图更具误导性。
    同文书内有多张候选时，取离缺陷页最近的，避免挂到文书另一端不相关的签名栏。
    """
    checks = (sig or {}).get('checks') or []
    if not checks:
        return findings
    docs = (seg or {}).get('docs', []) or []
    # 页 -> 文书类型 归属表（一页可能被归入多类，全部保留）
    page_to_docs = {}
    for d in docs:
        t = d.get('type')
        if not t:
            continue
        for p in (d.get('pages') or []):
            page_to_docs.setdefault(p, set()).add(t)

    for f in findings:
        # 仅对签名类缺陷（RULE_DOC 覆盖的规则）挂载签名图像证据，避免无关缺陷被塞入签名图
        rule_doc = RULE_DOC.get(f.get('rule_id'))
        if not rule_doc:
            continue
        f_page = f.get('page')
        # 缺陷归属的文书集合：规则映射 > 缺陷自带 doc 名 > 缺陷页所在文书
        f_docs = {rule_doc}
        f_doc_name = (f.get('doc') or '').strip()
        if f_doc_name:
            for d in docs:
                if f_doc_name in (d.get('name') or '') or f_doc_name in (d.get('type') or ''):
                    f_docs.add(d.get('type'))
        if f_page is not None:
            f_docs |= page_to_docs.get(f_page, set())

        matched = []
        # 1) 同页
        if f_page is not None:
            matched = [c for c in checks if c['page'] == f_page]
        # 2) 同文书：签名图页归属的文书 与 缺陷归属文书 有交集
        if not matched and f_docs:
            for c in checks:
                if f_docs & page_to_docs.get(c['page'], set()):
                    matched.append(c)
        if matched and f_page is not None:
            matched.sort(key=lambda c: abs(c['page'] - f_page))
        for c in matched[:2]:
            f.setdefault('comparisons', []).append({
                'label': f"签名区域图像核验 · {c['label']}",
                'page': c['page'], 'quote': c['verdict'],
                'image': c['image_url'], 'image_file': c['image'],
                'status': c['status'],
            })
    return findings
