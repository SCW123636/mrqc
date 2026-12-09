"""院内规则文档：Markdown/TXT 上传、预览，合并后注入内涵质控提示词。"""
import os, re, datetime
from . import config

os.makedirs(config.RULES_DIR, exist_ok=True)


def _safe(name):
    name = os.path.basename(name or 'rules.md')
    name = re.sub(r'[^\w\u4e00-\u9fa5.\-]', '_', name)
    if not name.lower().endswith(('.md', '.txt')):
        name += '.md'
    return name


def list_docs():
    out = []
    for f in sorted(os.listdir(config.RULES_DIR)):
        if f.lower().endswith(('.md', '.txt')):
            p = os.path.join(config.RULES_DIR, f)
            st = os.stat(p)
            out.append({'name': f, 'size': st.st_size,
                        'updated': datetime.datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M')})
    return out


def read_doc(name):
    p = os.path.join(config.RULES_DIR, _safe(name))
    if not os.path.exists(p):
        return ''
    return open(p, encoding='utf-8', errors='ignore').read()


def save_doc(name, content):
    p = os.path.join(config.RULES_DIR, _safe(name))
    with open(p, 'w', encoding='utf-8') as f:
        f.write(content or '')
    return _safe(name)


def delete_doc(name):
    p = os.path.join(config.RULES_DIR, _safe(name))
    if os.path.exists(p):
        os.remove(p)


def combined_text(max_chars=7000):
    docs = list_docs()
    docs.sort(key=lambda d: d['size'])  # 短文档优先完整保留，长文档占用剩余额度
    chunks = []
    for d in docs:
        chunks.append(f"## {d['name']}\n" + read_doc(d['name']))
    return '\n\n'.join(chunks)[:max_chars]
