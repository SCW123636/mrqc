"""病例接入：PDF/图片/文本 -> 分页纯文本。文本层可直接提取时优先使用，扫描页走 OCR。"""
import os, re, shutil, glob


def _write_pages(case_dir, pages, progress=None):
    pdir = os.path.join(case_dir, 'pages')
    os.makedirs(pdir, exist_ok=True)
    for i, text in enumerate(pages):
        with open(os.path.join(pdir, f'page_{i:03d}.txt'), 'w', encoding='utf-8') as f:
            f.write(text or '')
        if progress and (i % 10 == 0 or i == len(pages) - 1):
            progress(i + 1, len(pages), f'解析第 {i + 1}/{len(pages)} 页')
    return len(pages)


def _ocr_image(img_bytes):
    from . import ocr
    return ocr.image_to_text(img_bytes)


def ingest_pdf(src, case_dir, progress=None):
    import pymupdf
    doc = pymupdf.open(src)
    total = len(doc)
    pages = []
    scanned = False
    for i in range(total):
        page = doc[i]
        text = page.get_text('text') or ''
        if len(re.sub(r'\s', '', text)) < 30:
            if not scanned:
                scanned = True
                if progress:
                    progress(i, total, '检测到扫描件，正在加载 OCR 引擎')
            pix = page.get_pixmap(dpi=150)
            text = _ocr_image(pix.tobytes('png'))
        pages.append(text)
        if progress:
            progress(i + 1, total, f'解析第 {i + 1}/{total} 页')
    doc.close()
    return _write_pages(case_dir, pages)


def ingest_images(paths, case_dir, progress=None):
    pages = []
    for i, p in enumerate(paths):
        pages.append(_ocr_image(open(p, 'rb').read()))
        if progress:
            progress(i + 1, len(paths), f'OCR 第 {i + 1}/{len(paths)} 张')
    return _write_pages(case_dir, pages)


HEADINGS = ['病案首页', '入院记录', '出院记录', '出院小结', '首次病程', '病程记录', '医嘱单',
            '知情同意', '会诊记录', '手术记录', '检验报告', '检查报告', '护理记录', '体温单']


def ingest_docx(src, case_dir, progress=None):
    """DOCX 按文书标题切页，保留段落与表格文本。"""
    from docx import Document
    doc = Document(src)
    lines = []
    for p in doc.paragraphs:
        t = (p.text or '').strip()
        if t:
            lines.append(t)
    for table in doc.tables:
        for row in table.rows:
            cells = [(c.text or '').strip().replace('\n', ' ') for c in row.cells]
            t = ' | '.join([c for c in cells if c])
            if t:
                lines.append(t)
    pages, cur = [], []
    for line in lines:
        if (any(h in line for h in HEADINGS) and len(line) <= 40 and cur):
            pages.append('\n'.join(cur))
            cur = [line]
        else:
            cur.append(line)
    if cur:
        pages.append('\n'.join(cur))
    if not pages:
        pages = ['']
    if len(pages) == 1 and len(lines) > 60:
        pages = ['\n'.join(lines[i:i + 45]) for i in range(0, len(lines), 45)]
    if progress:
        progress(len(pages), len(pages), f'读取 DOCX {len(pages)} 页')
    return _write_pages(case_dir, pages)


def ingest_text(src, case_dir, progress=None):
    raw = open(src, encoding='utf-8', errors='ignore').read()
    parts = re.split(r'={3,}\s*PAGE\s*(\d+)\s*={3,}', raw)
    if len(parts) > 1:
        pages = [parts[i + 1].strip() for i in range(1, len(parts), 2)]
    else:
        pages = [p.strip() for p in raw.split('\f') if p.strip()] or [raw]
    if progress:
        progress(len(pages), len(pages), f'读取文本 {len(pages)} 页')
    return _write_pages(case_dir, pages)


def ingest_file(src, case_dir, progress=None):
    ext = os.path.splitext(src)[1].lower()
    if ext == '.pdf':
        return ingest_pdf(src, case_dir, progress)
    if ext in ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff'):
        return ingest_images([src], case_dir, progress)
    if ext in ('.txt', '.md', '.csv'):
        return ingest_text(src, case_dir, progress)
    if ext == '.docx':
        return ingest_docx(src, case_dir, progress)
    raise ValueError(f'暂不支持的文件类型：{ext}，请上传 PDF、DOCX、图片或文本')


def import_legacy_ocr(src_dir, case_dir, progress=None):
    files = sorted(glob.glob(os.path.join(src_dir, 'page_*.txt')))
    if not files:
        raise FileNotFoundError('未找到已解析的病历分页文本')
    pdir = os.path.join(case_dir, 'pages')
    os.makedirs(pdir, exist_ok=True)
    for i, f in enumerate(files):
        shutil.copyfile(f, os.path.join(pdir, f'page_{i:03d}.txt'))
        if progress and (i % 20 == 0 or i == len(files) - 1):
            progress(i + 1, len(files), f'载入第 {i + 1}/{len(files)} 页')
    return len(files)


def ingest_documents(case_id, case_dir, docs, progress=None):
    """按文书顺序解析并合并为同一次就诊的连续分页文本。

    返回每份文书的页范围，供 pipeline 回写数据库：
    [{'id': doc_id, 'page_start': 1, 'page_end': 12, 'pages': 12, 'status': 'parsed', 'error': ''}]
    """
    pdir = os.path.join(case_dir, 'pages')
    os.makedirs(pdir, exist_ok=True)
    # 先清空旧分页，避免重复归集时页序叠加
    for f in glob.glob(os.path.join(pdir, 'page_*.txt')):
        os.remove(f)

    total_docs = max(len(docs), 1)
    out = []
    total = 0
    for i, doc in enumerate(docs):
        did = doc.get('id') or f'doc-{i}'
        src = doc.get('file_path') or ''
        item = {'id': did, 'page_start': None, 'page_end': None, 'pages': 0,
                'status': 'parsed', 'error': ''}
        if not src or not os.path.exists(src):
            item.update(status='failed', error='原始文件不存在')
            out.append(item)
            continue
        tmp = os.path.join(case_dir, '.ingest', did)
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            n = ingest_file(
                src, tmp,
                (lambda d, t, m, _i=i: progress and progress(
                    (_i + (d / max(t, 1))) / total_docs, m)) if progress else None)
            src_pages = sorted(glob.glob(os.path.join(tmp, 'pages', 'page_*.txt')))
            if not src_pages:
                raise ValueError('未解析出任何文本页')
            start = total + 1
            for f in src_pages:
                shutil.copyfile(f, os.path.join(pdir, f'page_{total:03d}.txt'))
                total += 1
            item.update(page_start=start, page_end=total, pages=len(src_pages))
        except Exception as e:
            item.update(status='failed', error=f'{type(e).__name__}: {e}'[:200])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        out.append(item)
        if progress:
            progress((i + 1) / total_docs, f'已归集 {i + 1}/{len(docs)} 份文书')
    return out


IMG_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff')


def resolve_page_source(case, docs, no):
    """把统一页码映射到原始文件及其本地页：{'path','local','kind'}；无原件返回 None。"""
    for d in docs or []:
        s, e = d.get('page_start'), d.get('page_end')
        if not s or not e or not (s <= no <= e):
            continue
        p = d.get('file_path') or ''
        if not p or not os.path.exists(p):
            continue
        ext = os.path.splitext(p)[1].lower()
        if ext == '.pdf':
            return {'path': p, 'local': no - s + 1, 'kind': 'pdf'}
        if ext in IMG_EXTS:
            return {'path': p, 'local': 1, 'kind': 'image'} if no == s else None
    # 兼容旧病例：单一源文件即全篇
    src = (case.get('meta') or {}).get('source_path') or ''
    if src and os.path.exists(src):
        ext = os.path.splitext(src)[1].lower()
        if ext == '.pdf':
            return {'path': src, 'local': no, 'kind': 'pdf'}
        if ext in IMG_EXTS and no == 1:
            return {'path': src, 'local': 1, 'kind': 'image'}
    return None


def read_pages(case_dir):
    """读取分页文本。文件按 0 起始编号，对外统一返回 1 起始页码（与PDF实际页码一致）。"""
    pages = {}
    pattern = os.path.join(case_dir, 'pages', 'page_*.txt')
    if not glob.glob(pattern):
        pattern = os.path.join(case_dir, 'page_*.txt')
    for f in sorted(glob.glob(pattern)):
        m = re.search(r'page_(\d+)', os.path.basename(f))
        if m:
            pages[int(m.group(1)) + 1] = open(f, encoding='utf-8').read()
    return pages


def page_image(case_dir, case, no, dpi=150, docs=None):
    """按需渲染原始扫描页（带缓存），供问题页回看原件。支持多文书按页映射。"""
    info = resolve_page_source(case, docs, no)
    if not info:
        return None, None
    src = info['path']
    if info['kind'] == 'pdf':
        import pymupdf
        doc = pymupdf.open(src)
        try:
            local = info['local']
            if local < 1 or local > len(doc):
                return None, None
            out_dir = os.path.join(case_dir, 'pagecache')
            os.makedirs(out_dir, exist_ok=True)
            out = os.path.join(out_dir, f'page_{no:03d}_{int(dpi)}.jpg')
            if not os.path.exists(out):
                pix = doc[local - 1].get_pixmap(dpi=int(dpi))
                tmp = out + '.tmp'
                with open(tmp, 'wb') as f:
                    f.write(pix.tobytes('jpeg', jpg_quality=82))
                os.replace(tmp, out)
            return out, 'image/jpeg'
        finally:
            doc.close()
    import mimetypes
    return src, mimetypes.guess_type(src)[0] or 'image/jpeg'


def count_pages(case_dir):
    for sub in ('pages', ''):
        n = len(glob.glob(os.path.join(case_dir, sub, 'page_*.txt')))
        if n:
            return n
    return 0


def read_page(case_dir, no):
    """只读取指定页文本，避免查看原文时把整份病例载入内存。"""
    for sub in ('pages', ''):
        p = os.path.join(case_dir, sub, f'page_{no - 1:03d}.txt')
        if os.path.exists(p):
            return open(p, encoding='utf-8').read()
    return None
