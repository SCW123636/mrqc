"""规则制定：草稿 → 管理员确认生效 → 写入规则集（写前备份、可回滚）。

病历质控草稿确认后写入 registry.json（规则注册表，评分口径随之变化）；
合同审核草稿确认后写入 contract_custom_rules.json（审核时追加执行）。
草稿本身不改任何线上口径，只有确认生效才落盘；每次落盘前先备份原文件。
"""
import datetime
import json
import os
import re
import tempfile

from . import config, contracts, rulereg

DOMAINS = ('record_qc', 'contract_review')
SEVERITIES = ('high', 'medium', 'low')
RECORD_ID = re.compile(r'^[A-Z][A-Z0-9]*(-[A-Z0-9]+)+$')
CONTRACT_ID = re.compile(r'^CTR-[A-Z0-9]+(-[A-Z0-9]+)*$')
MAX_PATTERN = 200
_NOISE = re.compile(r'[\s，,。；;：:、（）()\[\]【】“”"\'·\-]')


def _today():
    return datetime.date.today().isoformat()


def contract_rules_path():
    return os.path.join(config.RULES_DIR, 'contract_custom_rules.json')


def backup_dir():
    return os.path.join(config.RULES_DIR, 'backups')


def _text(value, limit, field, required=True):
    text = value.strip() if isinstance(value, str) else ''
    if required and not text:
        raise ValueError(f'{field}不能为空')
    if len(text) > limit:
        raise ValueError(f'{field}不能超过 {limit} 字')
    return text


def _norm(title):
    return _NOISE.sub('', title or '')


def normalize_record(payload):
    p = payload or {}
    rule_id = _text(p.get('id'), 40, '规则编号').upper()
    if not RECORD_ID.match(rule_id):
        raise ValueError('规则编号格式应类似 R-DOC-01（大写字母、数字与连字符）')
    section_key = _text(p.get('section_key'), 40, '评分章节')
    if section_key not in config.SECTION_MAP:
        raise ValueError('评分章节不在院内评分表范围内')
    origin = (p.get('origin') or 'rule').strip()
    if origin not in rulereg.ORIGINS:
        raise ValueError('规则来源类型非法')
    evidence_kind = (p.get('evidence_kind') or 'hard').strip()
    if evidence_kind not in rulereg.EVIDENCE_KINDS:
        raise ValueError('证据类型非法')
    try:
        deduction = float(p.get('deduction') or 0)
    except (TypeError, ValueError):
        raise ValueError('扣分必须是数字') from None
    if deduction < 0 or deduction > 100:
        raise ValueError('扣分需在 0 到 100 之间')
    return {
        'id': rule_id,
        'name': _text(p.get('name'), 120, '质控点'),
        'origin': origin,
        'section_key': section_key,
        'section_name': config.SECTION_MAP[section_key]['name'],
        'dimension': _text(p.get('dimension'), 40, '质控维度'),
        'deduction': int(deduction) if deduction.is_integer() else deduction,
        'grade_clause': _text(p.get('grade_clause'), 200, '等级条款', required=False),
        'veto': bool(p.get('veto')),
        'source': _text(p.get('source'), 500, '依据'),
        'evidence_kind': evidence_kind,
        'enabled': True,
        'version': _text(p.get('version'), 30, '版本', required=False) or _today(),
        'effective_from': _text(p.get('effective_from'), 30, '生效日期', required=False) or _today(),
        'rule_code': _text(p.get('rule_code'), 60, '规则编码', required=False),
    }


def normalize_contract(payload):
    p = payload or {}
    rule_id = _text(p.get('id'), 40, '规则编号').upper()
    if not CONTRACT_ID.match(rule_id):
        raise ValueError('合同规则编号应以 CTR- 开头，例如 CTR-CUSTOM-01')
    severity = (p.get('severity') or 'medium').strip()
    if severity not in SEVERITIES:
        raise ValueError('风险等级仅支持 high / medium / low')
    pattern = _text(p.get('pattern'), MAX_PATTERN, '判定线索')
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f'判定线索不是合法正则表达式：{exc}') from None
    return {
        'id': rule_id,
        'title': _text(p.get('title'), 80, '规则名称'),
        'category': _text(p.get('category'), 40, '分类', required=False) or '自定义规则',
        'severity': severity,
        'pattern': pattern,
        'explanation': _text(p.get('explanation'), 300, '风险解释'),
        'suggestion': _text(p.get('suggestion'), 300, '处理建议', required=False),
        'source': _text(p.get('source'), 300, '依据', required=False),
        'enabled': True,
    }


def normalize(domain, payload):
    if domain == 'record_qc':
        return normalize_record(payload)
    if domain == 'contract_review':
        return normalize_contract(payload)
    raise ValueError('domain 仅支持 record_qc / contract_review')


def _drop_empty(entry):
    return {k: v for k, v in entry.items() if not (k == 'rule_code' and not v)}


def _prepare_registry(entry, kind):
    path = rulereg.REGISTRY_PATH
    with open(path, 'rb') as f:
        raw = f.read()
    rules, old_version = rulereg.validate(raw)
    payload = json.loads(raw.decode('utf-8'))
    index = {rule.id: pos for pos, rule in enumerate(rules)}
    if kind == 'revise':
        if entry['id'] not in index:
            raise ValueError(f"注册表中没有 {entry['id']}，无法修订")
        existing = rules[index[entry['id']]]
        entry = dict(entry)
        entry['origin'] = existing.origin
        entry['rule_code'] = entry['rule_code'] or existing.rule_code
        payload['rules'][index[entry['id']]] = _drop_empty(entry)
    else:
        if entry['id'] in index:
            raise ValueError(f"规则编号 {entry['id']} 已存在，请改用修订")
        for rule in rules:
            if rule.section_key == entry['section_key'] and _norm(rule.name) == _norm(entry['name']):
                raise ValueError(f"注册表中已有同类规则 {rule.id}（{rule.name}），请核对是否重复")
        payload['rules'].append(_drop_empty(entry))
    newline = '\r\n' if b'\r\n' in raw else '\n'
    new_raw = json.dumps(payload, ensure_ascii=False, indent=2).replace('\n', newline).encode('utf-8')
    _, new_version = rulereg.validate(new_raw)
    return path, raw, new_raw, old_version, new_version


def _prepare_contract(entry, kind):
    path = contract_rules_path()
    raw = b''
    data = {'schema': 1, 'rules': []}
    if os.path.exists(path):
        with open(path, 'rb') as f:
            raw = f.read()
        data = json.loads(raw.decode('utf-8'))
    rules = list(data.get('rules') or [])
    ids = {rule.get('id') for rule in rules}
    if kind == 'revise':
        if entry['id'] not in ids:
            raise ValueError(f"自定义规则中没有 {entry['id']}，无法修订")
        rules = [entry if rule.get('id') == entry['id'] else rule for rule in rules]
    else:
        if entry['id'] in ids:
            raise ValueError(f"规则编号 {entry['id']} 已存在，请改用修订")
        rules.append(entry)
    data['schema'] = 1
    data['rules'] = rules
    new_raw = json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')
    return path, raw, new_raw, '', ''


def _backup(path, raw):
    if not raw:
        return ''
    os.makedirs(backup_dir(), exist_ok=True)
    name = f"{os.path.basename(path)}.{datetime.datetime.now().strftime('%Y%m%d%H%M%S%f')}.bak"
    with open(os.path.join(backup_dir(), name), 'wb') as f:
        f.write(raw)
    return name


def _atomic_write(path, data):
    directory = os.path.dirname(path) or '.'
    fd, tmp = tempfile.mkstemp(dir=directory, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def apply(draft):
    """把草稿写入规则集：先备份原文件，再原子替换，最后让运行时重新加载。"""
    domain = draft.get('domain')
    entry = normalize(domain, draft.get('payload'))
    kind = draft.get('kind') or 'new'
    if domain == 'record_qc':
        path, raw, new_raw, old_version, new_version = _prepare_registry(entry, kind)
    else:
        path, raw, new_raw, old_version, new_version = _prepare_contract(entry, kind)
    backup = _backup(path, raw)
    _atomic_write(path, new_raw)
    rulereg.reload()
    contracts.reset_custom_rules()
    return {'path': path, 'backup': backup, 'entry': entry, 'kind': kind,
            'old_version': old_version, 'new_version': new_version}


def list_backups():
    directory = backup_dir()
    if not os.path.isdir(directory):
        return []
    items = []
    for name in sorted(os.listdir(directory), reverse=True):
        if not name.endswith('.bak'):
            continue
        full = os.path.join(directory, name)
        stat = os.stat(full)
        items.append({
            'name': name,
            'target': name.rsplit('.', 2)[0],
            'size': stat.st_size,
            'created_at': datetime.datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
        })
    return items


def restore(name):
    """用备份覆盖当前规则集；写入前按目标文件自身格式校验内容。"""
    if not isinstance(name, str) or '/' in name or '\\' in name or not name.endswith('.bak'):
        raise ValueError('备份名称非法')
    source = os.path.join(backup_dir(), name)
    if not os.path.isfile(source):
        raise LookupError('备份不存在')
    with open(source, 'rb') as f:
        raw = f.read()
    target_name = name.rsplit('.', 2)[0]
    if target_name == 'registry.json':
        rulereg.validate(raw)
        target = rulereg.REGISTRY_PATH
    else:
        json.loads(raw.decode('utf-8'))
        target = os.path.join(config.RULES_DIR, target_name)
    _atomic_write(target, raw)
    rulereg.reload()
    contracts.reset_custom_rules()
    return {'path': target, 'restored_from': name}
