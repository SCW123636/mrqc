"""病例级检索与知识工具：供内涵质控 function calling 使用。

工具用 MCP（mcp.server.mcpserver）注册：函数签名与 docstring 即工具 schema，
新增工具只需加一个带类型标注的函数，tool_schemas() 与 run_tool() 自动生效。
"""
import contextvars, datetime, inspect, json, os, re, threading, time
from typing import Literal

from mcp.server.mcpserver import MCPServer

from . import config

_PAGES = contextvars.ContextVar('qc_pages', default={})

with open(os.path.join(config.BASE_DIR, 'icd_subset.json'), encoding='utf-8') as _f:
    ICD = json.load(_f)
with open(os.path.join(config.BASE_DIR, 'drug_subset.json'), encoding='utf-8') as _f:
    DRUG = json.load(_f)

server = MCPServer('qc-case-tools')

_CALLS = []
_CALLS_LOCK = threading.Lock()


def set_pages(pages):
    _PAGES.set(pages)


def _pages():
    return _PAGES.get() or {}


@server.tool()
def search_record(keywords: list[str], top_k: int = 3) -> dict:
    """在本份住院病历OCR文本中按关键词检索，返回最相关页的页码与原文片段。"""
    if isinstance(keywords, str):
        keywords = [keywords]
    kws = [k for k in keywords if k]
    scored = []
    for no, text in _pages().items():
        hits = sum(text.count(k) for k in kws)
        if hits:
            scored.append((hits, no, text))
    scored.sort(key=lambda x: (-x[0], x[1]))
    res = []
    for hits, no, text in scored[:top_k]:
        snippets = []
        for k in kws:
            i = text.find(k)
            if i >= 0:
                snippets.append(re.sub(r'\s+', ' ', text[max(0, i - 60):i + 160]))
        res.append({'page': no, 'hits': hits, 'snippets': snippets[:3]})
    return {'result': res if res else '无命中，请换关键词'}


@server.tool()
def get_record_page(page: int) -> dict:
    """读取病历指定页码的完整OCR文本。"""
    try:
        page = int(page)
    except (TypeError, ValueError):
        return {'error': '页码必须为整数'}
    if page in _pages():
        return {'page': page, 'text': _pages()[page]}
    return {'error': f'页 {page} 不存在'}


@server.tool()
def lookup_icd(query: str) -> dict:
    """查询ICD-10编码参考库（院内子集），校验诊断与编码是否匹配。"""
    q = str(query).strip()
    hits = []
    for code, info in ICD.items():
        if q.lower() in code.lower() or q in info.get('name', '') or info.get('name', '') in q:
            hits.append({'code': code, **info})
    return {'result': hits[:8] if hits else '编码库子集无此条目，请以病历原文为准'}


def _parse(s):
    s = str(s or '').strip().replace('/', '-')
    for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f'无法解析时间: {s}')


@server.tool()
def calc_date(op: Literal['days_between', 'hours_between', 'deadline_check'],
              start: str, end: str | None = None, limit_hours: float | None = None) -> dict:
    """日期/时限计算：days_between/hours_between/deadline_check。"""
    a = _parse(start)
    if op == 'days_between':
        return {'days': (_parse(end) - a).days}
    if op == 'hours_between':
        return {'hours': round((_parse(end) - a).total_seconds() / 3600, 2)}
    if op == 'deadline_check':
        h = (_parse(end) - a).total_seconds() / 3600
        return {'elapsed_hours': round(h, 2), 'limit_hours': limit_hours,
                'within_limit': h <= float(limit_hours),
                'overdue_hours': round(max(0, h - float(limit_hours)), 2)}
    return {'error': f'未知 op: {op}'}


@server.tool()
def lookup_drug(name: str) -> dict:
    """查询药品知识（院内子集）：类别、适应症、禁忌、配伍、耐药提示。"""
    q = str(name).strip()
    hits = [{'drug': k, **v} for k, v in DRUG.items() if q in k or k in q]
    return {'result': hits if hits else '药品库子集无此条目'}


def _tools():
    return server._tool_manager.list_tools()


def _record(name, args, ok, started):
    with _CALLS_LOCK:
        _CALLS.append({'tool': name, 'args': args, 'ok': ok,
                       'ms': round((time.time() - started) * 1000, 1)})


def reset_calls():
    with _CALLS_LOCK:
        _CALLS.clear()


def calls():
    with _CALLS_LOCK:
        return list(_CALLS)


def call_summary():
    by_tool = {}
    for c in calls():
        item = by_tool.setdefault(c['tool'], {'calls': 0, 'failed': 0})
        item['calls'] += 1
        item['failed'] += 0 if c['ok'] else 1
    return {'total': sum(v['calls'] for v in by_tool.values()), 'by_tool': by_tool}


def run_tool(name, args):
    """按注册表分发；模型多传的参数直接忽略，异常转成 error 结果回传模型。"""
    started = time.time()
    fn = next((t.fn for t in _tools() if t.name == name), None)
    if fn is None:
        _record(name, args, False, started)
        return {'error': f'未知工具 {name}'}
    try:
        params = inspect.signature(fn).parameters
        result = fn(**{k: v for k, v in (args or {}).items() if k in params})
        _record(name, args, 'error' not in result, started)
        return result
    except Exception as e:
        _record(name, args, False, started)
        return {'error': f'{type(e).__name__}: {e}'}


def tool_schemas():
    n = len(_pages())
    out = []
    for t in _tools():
        desc = t.description or ''
        if t.name == 'search_record':
            desc = f'在本份住院病历（{n}页OCR文本）中按关键词检索，返回最相关页的页码与原文片段。'
        out.append({'type': 'function', 'function': {
            'name': t.name, 'description': desc, 'parameters': t.parameters}})
    return out
